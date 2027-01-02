from hashlib import sha256
import json
import os
from pathlib import Path

import pytest
import yaml

from dich_truyen_agent.models import BookState, ChapterCatalog
from dich_truyen_agent.paths import chapter_filename
from dich_truyen_agent.storage import load_yaml_model
from tools.hybrid_benchmark.v2133.access import allowed, physical, prepare_slice

BOOK = "gou-zai-chu-sheng-mo-men-dang-ren-cai"
LOCKS = {"eval_open": True, "freeze_digest": "x"}


def test_closed_even_when_manifest_claims_open():
    with pytest.raises(PermissionError, match="reserved"):
        allowed(BOOK, 1100, "raw", "eval", LOCKS, {(BOOK, 1100, "raw")}, set())


@pytest.mark.parametrize(
    ("end", "lookahead", "exposed", "omit_kind", "reason"),
    [
        (1100, (), (), None, "reserved"),
        (1099, (1100,), (), None, "reserved"),
        (1099, (), (1098,), None, "exposed"),
        (1099, (), (1099,), None, "exposed"),
        (1099, (), (1097,), None, "exposed"),
        (1099, (), (), "translation", "outside manifest"),
        (1099, (), (), "snapshot", "outside manifest"),
        (1099, (1100,), (), "lookahead", "outside manifest"),
    ],
)
def test_denied_requests_before_io(
    monkeypatch, end, lookahead, exposed, omit_kind, reason
):
    def unexpected(*_args, **_kwargs):
        pytest.fail("authorization must run before file I/O")

    for method in ("open", "lstat", "stat", "mkdir"):
        monkeypatch.setattr(Path, method, unexpected)
    requests = {
        (BOOK, 1098, "translation"),
        (BOOK, 1097, "snapshot"),
        *((BOOK, cid, "raw") for cid in range(1099, end + 1)),
        *((BOOK, cid, "raw") for cid in lookahead if omit_kind != "lookahead"),
    }
    requests = {item for item in requests if item[2] != omit_kind}
    with pytest.raises(PermissionError, match=reason):
        prepare_slice(
            Path("unread-source"),
            Path("unwritten-target"),
            {
                "book": BOOK,
                "group": "eval",
                "start": 1099,
                "end": end,
                "predecessor": 1098,
                "snapshot": 1097,
                "lookahead": lookahead,
            },
            LOCKS,
            entries=requests,
            exposed={(BOOK, cid) for cid in exposed},
        )


@pytest.fixture
def fixture_slice(tmp_path):
    source = tmp_path / "fixtures" / "synthetic"
    target = tmp_path / ".tmp-bench" / "v2133" / "experiment" / "1" / "B" / "slice"

    def put(relative, data):
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return sha256(data).hexdigest()

    def yaml_put(relative, value):
        put(relative, yaml.safe_dump(value).encode())

    book = "synthetic"
    yaml_put(
        "book.yaml",
        {"book_slug": book, "source_url": "https://example.test", "title": book},
    )
    yaml_put("style.yaml", {"profile": "general"})
    yaml_put("glossary.yaml", {"terms": {"finished-book": {"source": "future"}}})
    yaml_put("checkpoints/crawl-approved.yaml", {"sentinel": True})
    yaml_put(
        "checkpoints/glossary-snapshots/chapter-0004.yaml",
        {
            "terms": {
                "old": {"source": "chapter_4_proposal"},
                "future": {"source": "chapter_5_proposal"},
            }
        },
    )
    catalog = []
    state = []
    for cid in (4, 5, 6, 7, 8):
        title = f"Title {cid}"
        filename = chapter_filename(cid, title)
        catalog.append(
            {
                "chapter_id": cid,
                "slug": f"title-{cid}",
                "original_title": title,
                "source_url": f"https://example.test/{cid}",
                "raw_filename": filename,
                "translation_filename": filename,
            }
        )
        stages = {"chapter_id": cid}
        for key, directory in (("raw", "raw"), ("translation", "translations")):
            relative = f"{directory}/{filename}"
            digest = put(relative, f"synthetic {key} {cid}".encode())
            stages[key] = {
                "status": "completed",
                "sha256": digest,
                "canonical_path": relative,
            }
        state.append(stages)
    yaml_put("chapters.yaml", {"chapters": catalog})
    yaml_put("state.yaml", {"chapters": state})
    spec = {
        "book": book,
        "group": "dev",
        "start": 5,
        "end": 6,
        "predecessor": 4,
        "snapshot": 4,
        "lookahead": (7,),
    }
    entries = {
        (book, 4, "translation"),
        (book, 4, "snapshot"),
        *((book, cid, "raw") for cid in (5, 6, 7)),
    }
    return source, target, spec, entries


def clone(fixture_slice, tmp_path, *, target=None):
    source, default_target, spec, entries = fixture_slice
    return prepare_slice(
        source,
        target or default_target,
        spec,
        {},
        entries=entries,
        exposed=set(),
        project_root=tmp_path,
    )


def test_clones_only_authorized_artifacts(fixture_slice, tmp_path, monkeypatch):
    source, target, _, _ = fixture_slice
    original = Path.open

    def guarded(path, *args, **kwargs):
        if path.is_relative_to(source):
            relative = path.relative_to(source)
            if relative.parts[0] == "raw":
                assert relative.name[:4] in {"0005", "0006", "0007"}
            if relative.parts[0] == "translations":
                assert relative.name[:4] == "0004"
            assert relative.name not in {"glossary.yaml", "crawl-approved.yaml"}
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    assert clone(fixture_slice, tmp_path) == target
    catalog = load_yaml_model(target / "chapters.yaml", ChapterCatalog)
    state = load_yaml_model(target / "state.yaml", BookState)
    assert [chapter.chapter_id for chapter in catalog.chapters] == [4, 5, 6, 7]
    assert [chapter.translation.status for chapter in state.chapters] == [
        "completed",
        "pending",
        "pending",
        "pending",
    ]
    assert state.chapters[0].raw.status == "pending"
    assert sorted(p.name for p in (target / "raw").iterdir()) == [
        "0005-title-5.txt",
        "0006-title-6.txt",
        "0007-title-7.txt",
    ]
    assert sorted(p.name for p in (target / "translations").iterdir()) == [
        "0004-title-4.txt"
    ]
    assert not (target / "checkpoints").exists()
    assert set(yaml.safe_load((target / "glossary.yaml").read_bytes())["terms"]) == {
        "old"
    }
    receipt = json.loads((target / "reports" / "benchmark-scope.json").read_bytes())
    assert receipt["end"] == 6
    assert receipt["lookahead"] == [7]
    for relative, digest in receipt["source_hashes"].items():
        assert sha256((source / relative).read_bytes()).hexdigest() == digest
    for relative, digest in receipt["copied_hashes"].items():
        assert sha256((target / relative).read_bytes()).hexdigest() == digest
    translation = Path("translations", "0004-title-4.txt")
    assert not os.path.samefile(source / translation, target / translation)
    with pytest.raises(FileExistsError):
        clone(fixture_slice, tmp_path)


@pytest.mark.parametrize(
    "invalid", ["snapshot", "state_hash", "redirected_name", "hardlink"]
)
def test_invalid_input_rejected_before_output(fixture_slice, tmp_path, invalid):
    source, target, _, _ = fixture_slice
    if invalid == "snapshot":
        (source / "checkpoints/glossary-snapshots/chapter-0004.yaml").unlink()
    elif invalid == "state_hash":
        (source / "raw/0005-title-5.txt").write_text("changed")
    elif invalid == "redirected_name":
        catalog = source / "chapters.yaml"
        doc = yaml.safe_load(catalog.read_bytes())
        doc["chapters"][1]["raw_filename"] = "0008-title-8.txt"
        catalog.write_text(yaml.safe_dump(doc), encoding="utf8")
    else:
        original = source / "raw/0005-title-5.txt"
        moved = source / "raw/unrelated.txt"
        original.rename(moved)
        os.link(moved, original)
    with pytest.raises((ValueError, OSError)):
        clone(fixture_slice, tmp_path)
    assert not target.exists()


def test_path_validation(fixture_slice, tmp_path):
    source, _, _, _ = fixture_slice
    with pytest.raises(PermissionError, match="registered workspace path"):
        clone(fixture_slice, tmp_path, target=tmp_path / "books" / "experiment")
    with pytest.raises(PermissionError, match="unsafe path"):
        physical(source, source / "state.yaml:stream")
    with pytest.raises(PermissionError, match="unsafe path"):
        physical(source, source / ".." / "state.yaml")


def test_source_drift_prevents_receipt(fixture_slice, tmp_path, monkeypatch):
    from tools.hybrid_benchmark.v2133 import access

    source, target, _, _ = fixture_slice
    original = access._write

    def change_source(workspace, relative, data):
        original(workspace, relative, data)
        if relative == Path("state.yaml"):
            (source / "raw/0005-title-5.txt").write_text("changed during clone")

    monkeypatch.setattr(access, "_write", change_source)
    with pytest.raises(ValueError, match="source input changed"):
        clone(fixture_slice, tmp_path)
    assert not (target / "reports" / "benchmark-scope.json").exists()
    with pytest.raises(FileExistsError):
        clone(fixture_slice, tmp_path)


def test_reparse_parent_rejected_before_source_read(
    fixture_slice, tmp_path, monkeypatch
):
    import stat
    from types import SimpleNamespace

    source, target, _, _ = fixture_slice
    redirected = target.parent
    redirected.mkdir(parents=True)
    original = Path.lstat

    def reparse(path):
        if path == redirected:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR,
                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
            )
        return original(path)

    def unexpected(path, *_args, **_kwargs):
        pytest.fail("must reject a redirected target before reading source content")

    monkeypatch.setattr(Path, "lstat", reparse)
    monkeypatch.setattr(Path, "open", unexpected)
    with pytest.raises(PermissionError, match="link"):
        clone(fixture_slice, tmp_path)
    assert not target.exists()


@pytest.mark.parametrize(
    ("book", "chapter"),
    [("kiem-lai", 20), ("kiem-lai", 74), ("kiem-lai", 1080), (BOOK, 1543)],
)
def test_phase_three_holdouts_remain_reserved(book, chapter):
    with pytest.raises(PermissionError, match="reserved"):
        allowed(
            book,
            chapter,
            "snapshot",
            "eval",
            LOCKS,
            {(book, chapter, "snapshot")},
            set(),
        )


@pytest.mark.parametrize("protected", ["root", "target"])
def test_books_directory_is_always_protected(
    fixture_slice, tmp_path, monkeypatch, protected
):
    source, target, spec, entries = fixture_slice
    project_root = tmp_path
    if protected == "root":
        project_root /= "Books"
        project_root.mkdir()
        target = project_root / target.relative_to(tmp_path)
    else:
        target = target.with_name("books")

    def unexpected(*_args, **_kwargs):
        pytest.fail("must reject books path before reading or writing content")

    monkeypatch.setattr(Path, "open", unexpected)
    with pytest.raises(PermissionError, match="outside every books tree"):
        prepare_slice(
            source,
            target,
            spec,
            {},
            entries=entries,
            exposed=set(),
            project_root=project_root,
        )
    assert not target.exists()


def test_output_drift_prevents_receipt(fixture_slice, tmp_path, monkeypatch):
    from tools.hybrid_benchmark.v2133 import access

    _, target, _, _ = fixture_slice
    original = access._write

    def change_output(workspace, relative, data):
        original(workspace, relative, data)
        if relative == Path("glossary.yaml"):
            (target / "raw/0005-title-5.txt").write_text("changed during clone")

    monkeypatch.setattr(access, "_write", change_output)
    with pytest.raises(ValueError, match="clone output changed before receipt"):
        clone(fixture_slice, tmp_path)
    assert not (target / "reports" / "benchmark-scope.json").exists()
