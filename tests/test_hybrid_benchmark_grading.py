from uuid import uuid4

import pytest

from tools.hybrid_benchmark import grading as g, run, score


def fake(tmp_path, monkeypatch, note=False):
    monkeypatch.setattr(g.ws, "PROJECT_ROOT", tmp_path)
    root = tmp_path / ".tmp-bench" / "fake"
    root.mkdir(parents=True)
    rows = []
    receipts = {}
    for branch in score.BRANCHES:
        stages = ["final", "normalized", "local"] if branch == "selected" else ["final"]
        for stage in stages:
            (root / (branch + stage)).write_text("synthetic " + stage)
        (root / "raw").write_text("synthetic raw")
        receipts[branch] = run._digest(branch)
        rows.append(
            dict(
                book_slug="book",
                chapter_id=1515,
                branch=branch,
                run_id=str(uuid4()),
                label="author_note" if note else "prose",
                labels_digest="a" * 64,
                receipt=branch,
                raw_path="raw",
                raw_hash=run.sha256_file(root / "raw"),
                paths={s: branch + s for s in stages},
                artifacts={s: run.sha256_file(root / (branch + s)) for s in stages},
            )
        )
    g.prepare(root, rows, receipts)
    return root, rows, receipts


def respond(root, role, reviewer, score_value=8, note=False):
    (bundle,) = (root / "reviews-dev" / "bundles").glob("*.json")
    data = run._load(bundle)
    assert set(data) == {"challenge", "source", "texts", "label"}
    assert list(data["texts"]) == [f"text-{i}" for i in range(5)]
    rating = (
        dict.fromkeys(score.NOTE_CHECKS, True)
        if note
        else dict(values=[score_value] * 5, errors=0, findings=[], brackets_ok=True)
    )
    response = dict(
        challenge=data["challenge"],
        reviewer=reviewer,
        ratings=dict.fromkeys(data["texts"], rating),
    )
    g.register(root, "dev", role, response)
    return bundle


def test_reconstruct_reviews(tmp_path, monkeypatch):
    root, rows, receipts = fake(tmp_path, monkeypatch)
    first = str(uuid4())
    bundle = respond(root, "first", first)
    with pytest.raises(ValueError):
        respond(root, "second", first)
    respond(root, "second", str(uuid4()), 9)
    with pytest.raises(ValueError):
        g.verify(root, rows, receipts)
    respond(root, "judge", str(uuid4()), 7)
    result, digest = g.verify(root, rows, receipts)
    assert len(digest) == 64
    assert score.review_score(result["book", 1515, "selected"]["normalized"]) == (7, 0)
    for change in [dict(labels_digest="c" * 64), dict(run_id=str(uuid4()))]:
        with pytest.raises(ValueError):
            g.verify(root, [dict(rows[0], **change), *rows[1:]], receipts)
    with pytest.raises(ValueError):
        g.verify(root, rows, dict(receipts, A="1" * 64))
    bundle.write_text("{}")
    with pytest.raises(ValueError):
        g.verify(root, rows, receipts)


def test_notes(tmp_path, monkeypatch):
    root, rows, receipts = fake(tmp_path, monkeypatch, True)
    with pytest.raises(ValueError):
        respond(root, "first", str(uuid4()))
    for role in ["first", "second"]:
        respond(root, role, str(uuid4()), note=True)
    result, _ = g.verify(root, rows, receipts)
    assert result["book", 1515, "selected"]["local"]["status"] == "note_checked"


def test_regression_evidence(monkeypatch):
    from types import SimpleNamespace

    revision = uuid4().hex
    result = SimpleNamespace(returncode=1, stdout=b"1 passed in 0.05s")
    monkeypatch.setattr(g, "_revision", lambda: revision)
    monkeypatch.setattr(g.subprocess, "run", lambda *a, **kw: result)
    with pytest.raises(ValueError):
        g.regressions(revision)
    result.returncode = 0
    with pytest.raises(ValueError):
        g.regressions("wrong")
    evidence = g.regressions(revision)
    assert evidence["passed"] == 1 and evidence["revision"] == revision
    assert evidence["command"][-3:] == list(g.MATRIX)


def test_response_tampering(tmp_path, monkeypatch):
    import json

    root, rows, receipts = fake(tmp_path, monkeypatch)
    for role in ("first", "second"):
        respond(root, role, str(uuid4()))
    path = next((root / "reviews-dev").glob("*-first.json"))
    record = run._load(path)
    record["response"]["ratings"]["text-0"]["values"][0] = 10
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError):
        g.verify(root, rows, receipts)


@pytest.mark.parametrize("note", [False, True])
def test_unrequested_judge(tmp_path, monkeypatch, note):
    root, rows, receipts = fake(tmp_path, monkeypatch, note)
    for role in ("first", "second"):
        respond(root, role, str(uuid4()), note=note)
    with pytest.raises(ValueError):
        respond(root, "judge", str(uuid4()), note=note)
    assert not list((root / "reviews-dev").glob("*-judge.json"))
    g.verify(root, rows, receipts)
