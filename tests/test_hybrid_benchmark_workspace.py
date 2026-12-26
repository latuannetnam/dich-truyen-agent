import shutil

import pytest
import yaml

from dich_truyen_agent.storage import sha256_file
from tools.clone_book_benchmark import clone_book_for_benchmark
from tools.hybrid_benchmark import workspace as ws
from tools.hybrid_benchmark.manifest import SliceSpec
from test_clone_book_benchmark import make_slice_source


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "PROJECT_ROOT", tmp_path)
    root = tmp_path / ".tmp-bench" / "v2113"
    template = make_slice_source(tmp_path)
    source = tmp_path / "books" / "source-slug"
    clone_book_for_benchmark(
        template, source, "source-slug", start_chapter=5, end_chapter=5
    )
    (source / "style.yaml").write_text("name: synthetic\n")
    snapshots = source / "checkpoints" / "glossary-snapshots"
    snapshots.mkdir()
    snapshot = snapshots / "chapter-0001.yaml"
    shutil.copy2(template / "glossary.yaml", snapshot)
    spec = SliceSpec("test", source.name, 3, 4, snapshot.name, "kl_dev")
    return source, root, spec, snapshot


def test_safe_clone(setup):
    source, root, spec, snapshot = setup
    clone = ws.prepare_slice(source, root, spec, snapshot)
    assert clone.is_relative_to(root)
    assert (clone / "style.yaml").read_bytes() == (source / "style.yaml").read_bytes()
    assert len(list((clone / "translations").iterdir())) == 2
    assert len(ws._read(clone / "glossary.yaml")["terms"]) == 1
    assert ws.prepare_slice(source, root, spec, snapshot) != clone


@pytest.mark.parametrize("damage", ["predecessor", "missing", "approval", "path"])
def test_missing_evidence(setup, damage):
    source, root, spec, snapshot = setup
    if damage == "predecessor":
        next((source / "translations").iterdir()).write_text("changed")
    elif damage == "missing":
        snapshot.unlink()
    elif damage == "approval":
        (source / "checkpoints/crawl-approved.yaml").unlink()
    else:
        state = ws._read(source / "state.yaml")
        state["chapters"][0]["translation"]["canonical_path"] = "../outside"
        (source / "state.yaml").write_text(yaml.safe_dump(state))
    with pytest.raises((ValueError, FileNotFoundError)):
        ws.prepare_slice(source, root, spec, snapshot)


def test_existing_destination_survives(setup):
    source, root, _, _ = setup
    existing = root / "existing"
    existing.mkdir(parents=True)
    marker = existing / "keep"
    marker.touch()
    for invalid in (
        existing,
        source,
        source / "sub",
        source.parent,
        root.parent / "other",
    ):
        with pytest.raises(ValueError):
            ws.check_target(source, root, invalid)
    with pytest.raises(FileExistsError):
        clone_book_for_benchmark(source, existing, "existing", require_new=True)
    assert marker.exists()


def test_redirected_parent(setup):
    source, root, _, _ = setup
    root.mkdir(parents=True)
    link = root / "redirect"
    try:
        link.symlink_to(source, target_is_directory=True)
    except OSError:
        import subprocess

        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(source)], check=True
        )
    with pytest.raises(ValueError):
        ws.check_target(source, root, link / "sub")


def test_interrupted_clone(setup, monkeypatch):
    source, root, spec, snapshot = setup

    def interrupt(src, dst, *args, **kwargs):
        dst.mkdir()
        (dst / "partial").touch()
        raise InterruptedError

    with monkeypatch.context() as m:
        m.setattr(ws, "clone_book_for_benchmark", interrupt)
        with pytest.raises(InterruptedError):
            ws.prepare_slice(source, root, spec, snapshot)
    clone = ws.prepare_slice(source, root, spec, snapshot)
    assert len(list(root.rglob("partial"))) == 1
    assert not (clone / "partial").exists()


@pytest.mark.parametrize("stop_change", ["none", "replace", "introduce"])
def test_freeze_seed(setup, monkeypatch, stop_change):
    source, root, _, _ = setup

    def native(clone):
        assert ws._read(clone / "glossary.yaml")["terms"] == {}
        state = ws._read(clone / "state.yaml")
        (clone / "glossary.yaml").write_text(
            yaml.safe_dump(
                {
                    "terms": {
                        "seed": {"translation": "t", "source": "chapter_3_proposal"}
                    }
                }
            )
        )
        if stop_change != "introduce":
            (clone / ws.STOP_LIST).write_text("rejected: [confirmed]")
        assert len(state["chapters"]) == 3
        for ch in state["chapters"]:
            rel = ch["raw"]["canonical_path"].replace("raw/", "translations/")
            path = clone / rel
            path.write_text("native seed")
            ch["translation"].update(
                status="completed", canonical_path=rel, sha256=sha256_file(path)
            )
        (clone / "state.yaml").write_text(yaml.safe_dump(state))

    snapshot = ws.bootstrap_seed(source, root, native)
    spec = SliceSpec("kiem_lai_seed", source.name, 4, 5, "seed-0003.yaml", "kl_dev")
    if stop_change != "none":
        original = ws.clone_book_for_benchmark

        def tamper(src, dst, *args, **kwargs):
            original(src, dst, *args, **kwargs)
            location = snapshot.parent if stop_change == "replace" else dst
            (location / ws.STOP_LIST).write_text("rejected: [changed]")

        monkeypatch.setattr(ws, "clone_book_for_benchmark", tamper)
        with pytest.raises(ValueError, match="stop-list"):
            ws.prepare_slice(source, root, spec, snapshot)
        return
    clone = ws.prepare_slice(source, root, spec, snapshot)
    assert all(
        path.read_text() == "native seed" for path in (clone / "translations").iterdir()
    )
    assert len(list((clone / "translations").iterdir())) == 3
    assert list(ws._read(clone / "glossary.yaml")["terms"]) == ["seed"]
    assert ws._read(clone / ws.STOP_LIST) == {"rejected": ["confirmed"]}
    snapshot.write_text("terms: {}")
    with pytest.raises(ValueError, match="seed evidence"):
        ws.prepare_slice(source, root, spec, snapshot)


@pytest.mark.parametrize("operation", ["regular", "bootstrap"])
def test_changed_input_during_clone(setup, monkeypatch, operation):
    source, root, spec, snapshot = setup
    original = ws.clone_book_for_benchmark

    def change_before_copy(src, dst, *args, **kwargs):
        state = ws._read(src / "state.yaml")
        record = state["chapters"][0][
            "translation" if operation == "regular" else "raw"
        ]
        path = src / record["canonical_path"]
        path.write_text(path.read_text(encoding="utf-8") + " changed", encoding="utf-8")
        record["sha256"] = sha256_file(path)
        (src / "state.yaml").write_text(yaml.safe_dump(state), encoding="utf-8")
        original(src, dst, *args, **kwargs)

    monkeypatch.setattr(ws, "clone_book_for_benchmark", change_before_copy)
    with pytest.raises(ValueError, match="changed during clone"):
        if operation == "regular":
            ws.prepare_slice(source, root, spec, snapshot)
        else:
            ws.bootstrap_seed(
                source, root, lambda _: pytest.fail("unexpected translation")
            )
