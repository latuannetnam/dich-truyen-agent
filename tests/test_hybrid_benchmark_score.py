import json

import pytest
import yaml

from dich_truyen_agent.text_norm import normalize_cjk_punctuation
from tools.hybrid_benchmark import cli, run, workspace as ws
from tools.hybrid_benchmark.manifest import default_slices, manifest_digest
from tools.hybrid_benchmark.prepare import stage_legacy
from tools.hybrid_benchmark.score import (
    NOTE_CHECKS,
    blind,
    chapter_score,
    evaluate,
    passes_group,
    review_score,
)
from test_hybrid_benchmark_workspace import setup  # noqa: F401


SLICES = default_slices()


def review(n):
    return {"values": [n] * 5, "errors": 0, "brackets_ok": True}


@pytest.fixture
def rows():
    data = []
    for spec in SLICES:
        for cid in range(spec.start, spec.end + 1):
            note = cid in (1515, 1519)
            for branch in ("L0", "selected", "A"):
                score = 9 if branch == "A" else 8
                rating = (
                    {"status": "note_checked", **dict.fromkeys(NOTE_CHECKS, True)}
                    if note
                    else {"reviews": [review(score), review(score)]}
                )
                data.append(
                    dict(
                        book_slug=spec.book,
                        chapter_id=cid,
                        branch=branch,
                        manifest_digest=manifest_digest(SLICES),
                        input_digest="a" * 64,
                        label="author_note" if note else "prose",
                        raw_cjk=100,
                        active_seconds=10,
                        agy_tokens=100 if branch == "A" else 15,
                        operational_ok=True,
                        regressions_ok=True,
                        errors=0,
                        final=rating,
                        local_status="complete",
                        local=rating,
                        normalized=rating,
                    )
                )
    return data


def test_thresholds_are_per_group():
    m = dict(
        complete=True,
        errors=0,
        local=7.5,
        hybrid=8.0,
        agy=9.0,
        cost_ratio=0.15,
        throughput_ratio=0.80,
        operational_ok=True,
    )
    assert chapter_score((10, 0, 0, 0, 0)) == 2.5
    assert passes_group("kl_dev", m) and passes_group("kl_eval", m)
    assert not passes_group("gz_eval", m)
    assert passes_group("gz_eval", dict(m, throughput_ratio=0.90))
    for change in (
        dict(complete=False),
        dict(errors=1),
        dict(cost_ratio=0.151),
        dict(agy=9.01),
        dict(hybrid=7.99),
        dict(local=7.49),
        dict(local=float("nan")),
    ):
        assert not passes_group("kl_eval", dict(m, **change))


def test_group_failure(rows):
    result = evaluate(rows, SLICES)
    assert result["passed"] and result["coverage"] == 39
    assert len(result["slices"]) == 8 and result["historical"]["coverage"] == 6
    assert result["groups"]["gz_eval"]["note_count"] == 2
    rows[-2]["active_seconds"] = 25
    assert not evaluate(rows, SLICES)["passed"]


@pytest.mark.parametrize(
    "change",
    [
        dict(local_status="local_failed", local=None),
        dict(local_status="not_measured"),
        dict(input_digest="b" * 64),
        dict(active_seconds=float("inf")),
        dict(agy_tokens=None),
        dict(regressions_ok=False),
        dict(label="author_note"),
        dict(manifest_digest="wrong"),
        dict(final={"reviews": [review(0), review(0)]}),
    ],
)
def test_failure(rows, change):
    rows[1].update(change)
    assert not evaluate(rows, SLICES)["passed"]


def test_missing_duplicate_and_wrong_book(rows):
    assert not evaluate(rows[:-1], SLICES)["passed"]
    with pytest.raises(ValueError):
        evaluate(rows + rows[:1], SLICES)
    rows[0]["book_slug"] = SLICES[-1].book
    with pytest.raises(ValueError):
        evaluate(rows, SLICES)


def test_note_and_brackets(rows):
    assert normalize_cjk_punctuation("【abc】【xyz】") == "[abc][xyz]"
    rows[-2]["final"]["numbers"] = False
    assert not evaluate(rows, SLICES)["passed"]
    rows[-2]["final"]["numbers"] = True
    rows[1]["final"]["reviews"][0]["brackets_ok"] = False
    assert not evaluate(rows, SLICES)["passed"]


def test_blinding_and_adjudication():
    bundle, key = blind({"selected": "one", "A": "two"}, seed=45)
    assert not set(bundle).intersection(key.values())
    assert {key[k]: v for k, v in bundle.items()} == {"selected": "one", "A": "two"}
    for bad in [-1, 11, float("nan")]:
        with pytest.raises(ValueError):
            chapter_score((bad, 0, 0, 0, 0))
    assert review_score({"reviews": [review(0), review(0)]}) == (0, 0)
    for second in (review(8), dict(review(9), errors=1)):
        rating = {"reviews": [review(9), second]}
        with pytest.raises(ValueError):
            review_score(rating)
        assert review_score(dict(rating, adjudication=review(7))) == (7, 0)


@pytest.mark.parametrize("damage", ["none", "missing", "stale"])
def test_legacy_clone(setup, damage):  # noqa: F811
    source, root, spec, snapshot = setup
    approval = source / "checkpoints/crawl-approved.yaml"
    data = ws._read(approval)
    hashes = data["evidence_hashes"]
    del hashes["chapters.yaml"]
    raw = next(k for k in hashes if k.startswith("raw/"))
    if damage == "missing":
        del hashes[raw]
    if damage == "stale":
        hashes[raw] = "0" * 64
    approval.write_text(yaml.safe_dump(data))
    before = approval.read_bytes()
    if damage != "none":
        with pytest.raises(ValueError):
            stage_legacy(source, root, [spec])
        return
    clone = stage_legacy(source, root, [spec])
    ws._gate(clone)
    assert clone.name == source.name and approval.read_bytes() == before
    assert len(list((clone / "translations").iterdir())) == 2
    assert not ws._read(clone / "glossary.yaml")["terms"]
    assert (clone / "checkpoints/glossary-snapshots" / snapshot.name).is_file()


def test_cli_dev_only(tmp_path, monkeypatch, rows):
    root = tmp_path / ".tmp-bench" / "v2113"
    root.mkdir(parents=True)
    monkeypatch.setattr(ws, "PROJECT_ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "verify_sources", lambda *args: None)
    calls = []
    monkeypatch.setattr(
        cli,
        "run_slice",
        lambda spec, branch, *a, **kw: (
            calls.append((spec.key, branch)) or root / "receipt.json"
        ),
    )
    monkeypatch.setattr(
        cli,
        "read_manifest",
        lambda root: (SLICES, {s.book: tmp_path / s.book for s in SLICES}, {}),
    )
    (root / "receipt.json").write_text(json.dumps(dict(status="completed", rows=[])))
    assert cli.main(["run", "--group", "kl_dev", "--branches", "L0,A"]) == 0
    assert len(calls) == 6
    assert cli.main(["run", "--group", "gz_eval", "--branches", "L0,A"]) != 0
    assert cli.main(["freeze", "--candidate", "selected"]) != 0
    assert (
        cli.main(
            ["run", "--group", "kl_dev", "--branches", "B1", "--env-file", "../../.env"]
        )
        == 0
    )
    assert cli.main(["run", "--group", "kl_dev", "--branches", "selected"]) == 0
    for branch in ("B2", "B2a"):
        assert cli.main(["run", "--group", "kl_dev", "--branches", branch]) != 0
    assert len(calls) == 12
    for status, code, expected_exit, count in [
        ("blocked", None, 2, 1),
        ("blocked", "glossary_alias_collision", 3, 3),
        ("blocked", "llama_server_unavailable", 2, 1),
        ("paused", "quota_5h_floor", 2, 1),
    ]:
        calls.clear()
        (root / "receipt.json").write_text(
            json.dumps(
                dict(
                    status=status,
                    error_code=code,
                    trace_available=code is not None,
                    rows=[],
                )
            )
        )
        assert (
            cli.main(["run", "--group", "kl_dev", "--branches", "B1"]) == expected_exit
        )
        assert len(calls) == count
    (root / "scores.json").write_text(json.dumps(rows[:-30]))
    assert cli.main(["evaluate", "--group", "all"]) != 0


def test_cli_rejects_unbacked_scores_and_key_only_receipts(tmp_path, monkeypatch, rows):
    root = tmp_path / ".tmp-bench" / "v2113"
    root.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ws, "PROJECT_ROOT", tmp_path)
    from tools.hybrid_benchmark import prepare as prep

    labels = [
        dict(
            book_slug=SLICES[-1].book,
            chapter_id=i,
            label="author_note",
            reason="verified",
            source_sha256="b" * 64,
        )
        for i in (1515, 1519)
    ]
    stats = [
        dict(
            book_slug=s.book,
            chapter_id=i,
            chars=100,
            dialogue_ratio=0.4,
            method="count",
            source_sha256="b" * 64,
        )
        for s in SLICES
        if s.group == "kl_eval"
        for i in range(s.start, s.end + 1)
    ]

    def save(name, value):
        (root / name).write_text(json.dumps(value))

    save("labels.json", labels)
    save("kl-stats.json", stats)
    parent = tmp_path / "books" / SLICES[-1].book / "checkpoints"
    parent.mkdir(parents=True)
    (parent / "crawl-approved.yaml").write_text(
        "evidence_hashes: {chapters.yaml: digest}"
    )
    monkeypatch.setattr(
        prep,
        "_evidence",
        lambda src, specs: dict(
            raw={str(i): "b" * 64 for s in specs for i in range(s.start, s.end + 1)}
        ),
    )
    assert cli.main(["prepare", "--books", "books"]) == 0
    assert cli.main(["prepare", "--books", "books"]) != 0
    save("scores.json", rows[:51])
    assert cli.main(["evaluate", "--group", "kl_dev"]) != 0
    assert cli.main(["freeze", "--candidate", "selected"]) != 0
    data = json.loads((root / "manifest.json").read_text())
    candidate = dict(
        revision="c" * 40,
        settings={"mode": "balanced"},
        prompt_digest="f" * 64,
        thresholds={"min": 5},
    )
    receipts = []
    for spec in SLICES[:3]:
        for branch in ("L0", "B1", "A", "selected"):
            summary = dict(
                branch=branch,
                slice_key=spec.key,
                manifest_digest=data["manifest_digest"],
                input_digest="a" * 64,
                rows=[
                    dict(book_slug=spec.book, chapter_id=i, branch=branch)
                    for i in range(spec.start, spec.end + 1)
                ],
            )
            filename = f"{spec.key}-{branch}.json"
            save(filename, summary)
            receipts.append(filename)
    save(
        "proposal.json",
        dict(
            candidate=candidate,
            prepared_digest=data["prepared_digest"],
            receipts=receipts,
        ),
    )
    assert cli.main(["freeze", "--candidate", "selected"]) != 0
    assert not (root / "freeze.json").exists()
    assert cli.main(["evaluate", "--group", "all"]) != 0
    for row in rows[51:]:
        row["config_digest"] = run._digest(candidate)
    save("independent-scores.json", rows[51:])
    assert cli.main(["evaluate", "--group", "all"]) != 0
    labels[0]["label"] = "prose"
    save("labels.json", labels)
    with pytest.raises(ValueError):
        prep.read_manifest(root)
    assert cli.main(["evaluate", "--group", "all"]) != 0


def test_reports_diagnostic_scores_and_totals(rows):
    rows[1].update(local_status="local_failed", local=None)
    failed = evaluate(rows, SLICES)["groups"]["kl_dev"]
    assert failed["local_failed"] == 1 and failed["coverage"] == 16
    assert failed["diagnostics"]["hybrid"]["count"] == 17
    assert failed["diagnostics"]["local"]["count"] == 16
    rows[1].update(local_status="complete", local=rows[1]["final"])
    rows[1]["agy_tokens"] = 0
    rows[4]["agy_tokens"] = 30
    rows[2]["agy_tokens"] = 10
    rows[5]["agy_tokens"] = 190
    assert evaluate(rows, SLICES)["groups"]["kl_dev"]["cost_ratio"] == 0.15
    for row in rows:
        if row["branch"] == "A":
            row["agy_tokens"] = 0
    assert not evaluate(rows, SLICES)["passed"]


def test_blind_files_separate_key(monkeypatch, tmp_path):
    monkeypatch.setattr(ws, "PROJECT_ROOT", tmp_path)
    root = tmp_path / ".tmp-bench" / "v2113"
    root.mkdir(parents=True)
    outputs = {"selected": "one", "A": "two"}
    path = cli.write_blind_bundle(root, "synthetic", 12, outputs)
    key = json.loads(next(root.glob("key-*.json")).read_text())
    assert json.loads(path.read_text()) == blind(outputs, seed=key["seed"])[0]
    assert "selected" not in path.read_text()


def test_shared_digest_within_independent_slice(rows):
    spec = SLICES[3]
    for row in rows:
        if row["book_slug"] == spec.book and row["chapter_id"] == spec.start:
            row["input_digest"] = "b" * 64
    result = evaluate(rows, SLICES)
    assert not result["passed"]
    assert not result["groups"]["kl_eval"]["passed"]
    assert not result["slices"][spec.key]["complete"]
    assert result["groups"]["kl_dev"]["passed"]


def test_fractional_adjudication_boundary():
    rating = {"reviews": [review(8.2), review(7.2)]}
    with pytest.raises(ValueError, match="adjudication"):
        review_score(rating)
    assert review_score(dict(rating, adjudication=review(7))) == (7, 0)


def test_release_never_uses_a_pooled_average():
    from tools.hybrid_benchmark.score import release_decision

    groups = {"kl_dev": True, "kl_eval": True, "gz_eval": True}
    for n in (0, 1, 2):
        assert release_decision(groups, coverage=39, note_count=n, invalidated=False)
    for bad in (
        dict(groups, gz_eval=False),
        {"kl_dev": True},
        dict(groups, other=True),
        dict(groups, kl_dev=1),
    ):
        assert not release_decision(bad, coverage=39, note_count=0, invalidated=False)
    for n, c, i in [
        (0, 38, False),
        (1, 39, True),
        (False, 39, False),
        (3, 39, False),
        (2, 39.0, False),
        (0, 39, None),
    ]:
        assert not release_decision(groups, coverage=c, note_count=n, invalidated=i)


def test_freeze_provenance(tmp_path, monkeypatch):
    from dataclasses import asdict
    from uuid import uuid4
    from collections import defaultdict, Counter
    from tools.hybrid_benchmark import evidence as ev

    root = tmp_path / ".tmp-bench" / "private"
    root.mkdir(parents=True)
    monkeypatch.setattr(ws, "PROJECT_ROOT", tmp_path)
    from tools.hybrid_benchmark import lifecycle

    monkeypatch.setattr(lifecycle, "validate_terminal", lambda *a: None)
    monkeypatch.setattr(ev, "_verify_materials", lambda *a: None)
    revision = "a" * 40
    monkeypatch.setattr(ev, "_revision", lambda: revision)
    monkeypatch.setattr(ev, "verify_sources", lambda *args: None)
    monkeypatch.setattr(run, "_qa_counts", lambda *args: defaultdict(Counter))
    key = "b" * 64
    runtime_file = tmp_path / "server.bin"
    runtime_file.write_bytes(b"fixture")
    from types import SimpleNamespace

    monkeypatch.setattr(
        run,
        "configured_runtime",
        lambda: SimpleNamespace(**dict.fromkeys(ev.RUNTIME, str(runtime_file))),
    )
    source = dict(raw={}, files={}, snapshots={}, predecessors={})
    snapshots = tmp_path / "checkpoints" / "glossary-snapshots"
    snapshots.mkdir(parents=True)
    data = dict(
        sources={SLICES[0].book: str(tmp_path)},
        manifest_digest=manifest_digest(SLICES),
        labels=[],
        evidence={SLICES[0].book: source},
    )
    monkeypatch.setattr(ev, "read_manifest", lambda root: (SLICES, {}, data))
    paths = []
    prefixes = {}
    monkeypatch.setattr(ws, "_prefix", lambda clone, *args: prefixes[clone])
    for spec in SLICES[:3]:
        snapshot = snapshots / (
            "chapter-0003.yaml" if spec.snapshot == "seed-0003.yaml" else spec.snapshot
        )
        snapshot.write_text("schema_version: 1\nterms: {}\n", encoding="utf8")
        snapshot_hash = run.sha256_file(snapshot)
        source["snapshots"][spec.snapshot] = {"sha256": snapshot_hash}
        source["predecessors"][spec.key] = key
        for branch in ("A", "L0", "B1", "selected"):
            directory = root / f"{spec.key}-{branch.lower()}"
            clone = directory / spec.key
            clone.mkdir(parents=True)
            (clone / "style.yaml").write_text("name: synthetic")
            style = source["files"]["style.yaml"] = run.sha256_file(
                clone / "style.yaml"
            )
            (clone / "raw.txt").write_text("甲" * 100, encoding="utf8")
            raw = run.sha256_file(clone / "raw.txt")
            (clone / "final.txt").write_text("synthetic")
            records = prefixes[clone] = [
                dict(
                    chapter_id=i,
                    raw=dict(canonical_path="raw.txt", sha256=raw),
                    translation=dict(canonical_path="final.txt", sha256=key),
                )
                for i in range(1, spec.end + 1)
            ]
            inputs = dict(
                snapshot=snapshot_hash,
                predecessor=key,
                style=style,
                glossary=snapshot_hash,
                stop_list=None,
                raw=[raw] * (spec.end - spec.start + 1),
            )
            run_id = str(uuid4())
            legacy = branch in ("A", "L0")
            archived = legacy and spec != SLICES[1]
            cfg = run.OrchestratorConfig(
                workspace_root=clone,
                engine="agy" if branch == "A" else "hybrid",
                **dict.fromkeys(ev.RUNTIME, str(runtime_file)),
                start_at="translate",
                stop_after="translate",
                hybrid_quality_profile="legacy" if legacy else "balanced",
            )
            settings = cfg.model_dump(
                mode="json",
                exclude={"workspace_root", "run_id", "llama_url", *ev.RUNTIME},
            )
            if archived:
                for name in ev.QUALITY:
                    del settings[name]
            identity = dict(
                run_id=run_id,
                branch=branch,
                manifest_digest=data["manifest_digest"],
                input_digest=run._digest(inputs),
            )
            manifest = dict(
                **identity,
                slice=asdict(spec),
                revision=ev.BASELINE
                if archived
                else ev.B1
                if branch == "B1"
                else revision,
                settings=settings,
                endpoint_digest=run._digest(cfg.llama_url),
                inputs=inputs,
                comparison="operational_fresh_mining" if branch == "B1" else None,
                template=next(
                    iter(ev._archived_templates(ev.BASELINE if archived else ev.B1))
                )
                if archived or branch == "B1"
                else run.sha256_file(
                    run.Path(run.inspect.getfile(run.hybrid.LlamaServerRunner))
                ),
                file_hashes=dict.fromkeys(
                    ev.RUNTIME, None if branch == "A" else run.sha256_file(runtime_file)
                ),
                sampling=None if branch == "A" else ev.SAMPLING,
            )
            if not archived and branch != "B1":
                manifest["variant"] = branch
            if branch == "selected":
                candidate = ev.candidate_for(manifest)
                manifest["prompt_digest"] = candidate["prompt_digest"]
            run._save(directory / "manifest.json", manifest)
            rows = []
            calls = []
            for rec in records[spec.start - 1 :]:
                i = rec["chapter_id"]
                source["raw"][str(i)] = raw
                stages = ["final", "local"] if branch == "selected" else ["final"]
                products = {
                    stage: run.record_stage(
                        clone, spec.book, i, "attempt-1-" + stage, "synthetic"
                    )
                    .relative_to(directory)
                    .as_posix()
                    for stage in stages
                }
                row = dict(
                    book_slug=spec.book,
                    chapter_id=i,
                    branch=branch,
                    raw_cjk=100,
                    artifacts=products,
                    local_status="complete" if "local" in products else "not_measured",
                )
                if not archived:
                    row["status"] = "completed"
                rows.append(row)
                attempt_id = str(uuid4())
                if branch == "selected":
                    local = directory / products["local"]
                    run._save(
                        local.with_suffix(".json"),
                        dict(
                            run_id=run_id,
                            chapter_id=i,
                            attempt_id=attempt_id,
                            artifact=products["local"],
                            sha256=run.sha256_file(local),
                        ),
                    )
                calls.append(
                    dict(
                        id=str(uuid4()),
                        phase="chapter_translation",
                        attempt_id=attempt_id,
                        status="promoted"
                        if branch == "A" and archived
                        else "completed",
                        chapter_id=i,
                        backend="agy" if branch == "A" else "llama_server",
                        usage=dict(
                            input_tokens=900, cache_read_tokens=50, output_tokens=50
                        ),
                    )
                )
            if branch == "selected":
                for status in ("failed", "completed"):
                    calls.append(
                        dict(
                            id=str(uuid4()),
                            phase="glossary_mining",
                            status=status,
                            usage=dict(
                                input_tokens=10, cache_read_tokens=1, output_tokens=4
                            ),
                        )
                    )
            trace = dict(
                run_id=run_id,
                status="completed",
                start_at="translate",
                stop_after="translate",
                run_policy=ev.RunPolicy.from_config(cfg).model_dump(),
                invocations=calls,
                quota_wait_events=[dict(actual_seconds=10)],
                started_at="2026-01-01T00:00:00+00:00",
                finished_at="2026-01-01T00:01:50+00:00",
            )
            if archived and branch == "L0":
                for field in ev.QUALITY:
                    trace["run_policy"].pop(field)
            folder = clone / "reports" / "runs" / run_id
            folder.mkdir(parents=True)
            run._save(folder / "run_summary.json", trace)
            normalized = list(map(run._call, calls))
            if legacy:
                for call in normalized:
                    call["source_span"] = [0, 100]
            summary = dict(
                **identity,
                group=spec.group,
                slice_key=spec.key,
                book_slug=spec.book,
                rows=rows,
                calls=normalized,
                totals=run.summarize_calls(normalized),
                wall_seconds=117,
                wait_seconds=10,
                replay_seconds=0 if branch == "selected" else 20,
            )
            if not archived:
                summary.update(
                    status="completed", trace_available=True, error_code=None
                )
            paths.append(
                run._save(directory / "summary.json", summary)
                .relative_to(root)
                .as_posix()
            )
    run._save(
        root / "proposal.json",
        dict(candidate=candidate, prepared_digest=run._digest(data), receipts=paths),
    )
    with pytest.raises(ValueError, match="legacy parity"):
        ev.freeze_candidate(root, candidate)
    from tools.hybrid_benchmark import parity

    monkeypatch.setattr(parity, "compare", lambda revision: key)
    fresh = (root / paths[5]).parent / "manifest.json"
    runtime = dict(run._load(fresh), prompt_digest=None)
    pointer = root / "legacy-archive.json"
    for name in [paths[0], paths[5], "../fake/summary.json"]:
        pointer.write_text(json.dumps(dict(receipt=name)))
        with pytest.raises(ValueError, match="legacy parity"):
            ev.verified_legacy_parity(root, runtime, candidate)
    pointer.write_text(json.dumps(dict(receipt=paths[1])))
    proof = ev.verified_legacy_parity(root, runtime, candidate)
    runtime_file.write_bytes(b"changed")
    with pytest.raises(ValueError, match="legacy parity"):
        ev.verified_legacy_parity(root, runtime, candidate)
    runtime_file.write_bytes(b"fixture")
    fresh.write_text(json.dumps(dict(runtime, parity_digest=proof)))
    with monkeypatch.context() as patch:
        patch.setattr(parity, "compare", lambda revision: "f" * 64)
        with pytest.raises(ValueError):
            ev.freeze_candidate(root, candidate)
    with pytest.raises(ValueError, match="authenticated"):
        ev.freeze_candidate(root, candidate)
    assert not (root / "candidate.json").exists()

    def reviewed(root, rows, receipts):
        assert len(receipts) == 12 and len(rows) == 51
        for row in rows:
            row["regressions_ok"] = True
        assert sum(r["agy_tokens"] for r in rows if r["branch"] == "selected") == 90
        assert (
            sum(r["active_seconds"] for r in rows if r["branch"] == "selected") == 300
        )
        return {
            (r["book_slug"], r["chapter_id"], r["branch"]): {
                k: dict(reviews=[review(8), review(8)]) for k in r["artifacts"]
            }
            for r in rows
        }, key

    monkeypatch.setattr(ev, "verified_reviews", reviewed)
    for index, change in [
        (0, lambda r: r.update(variant="A", status="blocked")),
        (2, lambda r: r["rows"][-1].update(status="not_run")),
        (2, lambda r: r.update(status="blocked")),
        (3, lambda r: r["rows"][0].update(local_status="not_measured")),
        (3, lambda r: r["rows"][0]["artifacts"].update(local="../final.txt")),
        (3, lambda r: r["totals"].update(agy_total=0)),
        (3, lambda r: r["calls"].pop()),
        (3, lambda r: r.update(wait_seconds=0)),
        (3, lambda r: r.update(wall_seconds=20)),
        (1, lambda r: r["rows"].reverse()),
    ]:
        path = root / paths[index]
        original = path.read_bytes()
        receipt = json.loads(original)
        change(receipt)
        path.write_text(json.dumps(receipt))
        with pytest.raises(ValueError):
            ev.freeze_candidate(root, candidate)
        path.write_bytes(original)
    selected = (root / paths[3]).parent
    archive = (root / paths[0]).parent
    binding = next(selected.rglob("attempt-1-local.json"))
    for path, change in [
        (binding, lambda b: b.update(attempt_id=str(uuid4()))),
        (binding, lambda b: b.update(run_id=str(uuid4()))),
        (binding, lambda b: b.update(sha256=key)),
        (
            next(archive.rglob("run_summary.json")),
            lambda t: t["run_policy"].update(
                hybrid_quality_profile="balanced", hybrid_quality_revision="balanced-v1"
            ),
        ),
        (
            next(archive.rglob("run_summary.json")),
            lambda t: t["run_policy"].pop("batch_size"),
        ),
        (next(archive.rglob("run_summary.json")), lambda t: t.pop("started_at")),
        (selected / "manifest.json", lambda m: m.update(prompt_digest=key)),
        (selected / "manifest.json", lambda m: m.update(variant="L0")),
        (
            selected / "manifest.json",
            lambda m: m["settings"].update(hybrid_quality_profile="legacy"),
        ),
        (selected / "manifest.json", lambda m: m.update(revision=ev.B1)),
        (archive / "manifest.json", lambda m: m.update(branch="L0")),
        (archive / "manifest.json", lambda m: m.update(template="a" * 64)),
        (archive / "manifest.json", lambda m: m["slice"].update(end=9)),
        (next(archive.rglob("run_summary.json")), lambda m: m.update(status="blocked")),
        (next(archive.rglob("run_summary.json")), lambda m: m["invocations"].pop()),
    ]:
        original = path.read_bytes()
        changed = json.loads(original)
        change(changed)
        path.write_text(json.dumps(changed))
        with pytest.raises(ValueError):
            ev.freeze_candidate(root, candidate)
        path.write_bytes(original)
    result, _ = ev.development(root, candidate)
    assert result["historical"]["throughput_ratio"] is None
    assert result["timing"]["chapter"] == "allocated_equal_share"
    assert result["timing"]["slice"] == "native_trace_minus_wait"
    for changed in (dict(stop_list=key), dict(glossary=key)):
        manifest = run._load(selected / "manifest.json")
        clone = selected / SLICES[0].key
        with pytest.raises(ValueError):
            ev._inputs(
                root,
                clone,
                SLICES[0],
                source,
                dict(manifest["inputs"], **changed),
                prefixes[clone],
                tmp_path,
            )
    publish = ev._publish

    def fail_marker(path, value):
        if path.name == "freeze.json":
            raise OSError("simulated interruption")
        publish(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(ev, "_publish", fail_marker)
        with pytest.raises(OSError, match="simulated interruption"):
            ev.freeze_candidate(root, candidate)
    assert run._load(root / "candidate.json") == candidate
    assert not (root / "freeze.json").exists()
    with pytest.raises(ValueError):
        ev.freeze_candidate(root, dict(candidate, revision="wrong"))
    digest = ev.freeze_candidate(root, candidate)
    assert ev.check_freeze(root) == digest == run._digest(candidate)
    with pytest.raises(ValueError):
        ev.freeze_candidate(root, candidate)
    for name in ("candidate.json", "proposal.json", "freeze.json"):
        path = root / name
        original = path.read_bytes()
        path.write_text(json.dumps(dict(json.loads(original), revision="bad")))
        with pytest.raises(ValueError):
            ev.check_freeze(root)
        path.write_bytes(original)
    path = root / paths[3]
    row = run._load(path)["rows"][0]
    (path.parent / row["artifacts"]["local"]).write_text("changed")
    with pytest.raises(ValueError):
        ev.check_freeze(root)


@pytest.mark.parametrize("failed_note", [False, True])
def test_evaluate_all_cli_with_sealed_openings(
    failed_note, rows, tmp_path, monkeypatch, capsys
):
    from tools.hybrid_benchmark import evidence as ev, lifecycle, grading
    from uuid import uuid4

    root = tmp_path / ".tmp-bench" / "case"
    root.mkdir(parents=True)
    monkeypatch.setattr(ws, "PROJECT_ROOT", tmp_path)
    candidate = {"revision": "fake"}
    run._save(root / "proposal.json", {"candidate": candidate})
    run._save(root / "freeze.json", {"review_digest": "f" * 64})
    monkeypatch.setattr(ev, "check_freeze", lambda root: run._digest(candidate))
    monkeypatch.setattr(ev, "read_manifest", lambda root: (SLICES, {}, {}))
    monkeypatch.setattr(
        ev,
        "_scored_dev",
        lambda root, candidate: ({}, {"review_digest": "f" * 64}, rows[:51]),
    )
    monkeypatch.setattr(ev, "_revision", lambda: "fake")
    monkeypatch.setattr(
        grading, "regressions", lambda revision: dict(exit_code=0, passed=1)
    )
    (root / "synthetic").write_text("fake")
    for row in rows:
        row.update(
            run_id=str(uuid4()),
            labels_digest="1" * 64,
            raw_path="synthetic",
            raw_hash=run.sha256_file(root / "synthetic"),
        )
    lookup = {}
    for spec in SLICES:
        if spec.group == "kl_dev":
            continue
        for branch in ("selected", "L0", "A"):
            key = f"{spec.key}-{branch}"
            ledger = lifecycle._registry() / lifecycle._owner(root) / key
            ledger.mkdir(parents=True)
            run._save(ledger / "start-0.json", dict(directory=key))
            run._save(root / f"open-{key}.json", {})
            lookup[key + "/summary.json"] = spec.key, branch

    def validator(root, name, pending, data, candidate):
        key, branch = lookup[name]
        spec = pending.pop((key, branch))
        batch = []
        for row in rows:
            if (
                row["book_slug"] != spec.book
                or row["branch"] != branch
                or not spec.start <= row["chapter_id"] <= spec.end
            ):
                continue
            trial = {
                k: v
                for k, v in row.items()
                if k not in ("final", "local", "normalized", "regressions_ok")
            }
            stages = ["local", "final"] if branch == "selected" else ["final"]
            trial.update(
                paths=dict.fromkeys(stages, "synthetic"),
                artifacts=dict.fromkeys(stages, row["raw_hash"]),
                receipt=name,
            )
            batch.append(trial)
        return batch, run._digest(name)

    monkeypatch.setattr(ev, "validate_receipt", validator)

    def execute(action):
        return cli.main([action, "--root", str(root), "--group", "all"])

    assert execute("bundles") == 0
    assert execute("evaluate") == 2
    for bundle in (root / "reviews-eval" / "bundles").glob("*.json"):
        data = run._load(bundle)
        rating = (
            dict.fromkeys(NOTE_CHECKS, True)
            if data["label"] == "author_note"
            else dict(review(8), findings=[])
        )
        for role in ("first", "second"):
            if failed_note and role == "second" and data["label"] == "author_note":
                rating["numbers"] = False
            grading.register(
                root,
                "eval",
                role,
                dict(
                    reviewer=str(uuid4()),
                    challenge=data["challenge"],
                    ratings=dict.fromkeys(data["texts"], rating),
                ),
            )
    assert execute("evaluate") == (3 if failed_note else 0)
    report = run._load(next(root.glob("evaluation-*.json")))
    assert report["groups"]["gz_eval"]["failed_notes"] == (2 if failed_note else 0)
    assert report["candidate_digest"] == run._digest(candidate)
    assert report["development_review_digest"] == "f" * 64
    assert len(report["independent_review_digest"]) == 64
    assert f"coverage=39 passed={int(not failed_note)}" in capsys.readouterr().out
    rows[-2]["errors"] = 1
    assert execute("evaluate") == 2
    rows[-2]["errors"] = 0
    next(root.glob("open-*.json")).unlink()
    assert execute("evaluate") == 2


def test_runtime_trace_never_selects_a_file_to_hash(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from tools.hybrid_benchmark import evidence as ev

    good = tmp_path / "runtime"
    good.write_bytes(b"fake")
    other = tmp_path / "same-bytes"
    other.write_bytes(good.read_bytes())
    allowed = dict.fromkeys(ev.RUNTIME, str(good))
    monkeypatch.setattr(run, "configured_runtime", lambda: SimpleNamespace(**allowed))
    monkeypatch.setattr(ev, "sha256_file", lambda path: pytest.fail("unexpected hash"))
    for invalid in (
        "relative",
        "//remote/share/model",
        str(other),
        str(tmp_path / ".." / "file"),
        str(tmp_path),
        None,
    ):
        trace = {"run_policy": dict(allowed, llama_lora=invalid)}
        with pytest.raises(ValueError):
            ev._trace_files(trace, {})


def test_configured_runtime_rejects_nonlocal_and_redirected_files(
    tmp_path, monkeypatch
):
    import stat
    from types import SimpleNamespace
    from pathlib import Path

    good = tmp_path / "model"
    good.write_bytes(b"fixture")
    assert run.local_runtime_file(good) == good
    for invalid in (
        "relative",
        "//server/share/model",
        tmp_path,
        tmp_path / ".." / "model",
    ):
        with pytest.raises(ValueError):
            run.local_runtime_file(invalid)
    original = Path.lstat
    for mode, attributes in (
        (stat.S_IFLNK, 0),
        (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
    ):

        def redirected(path):
            if path == tmp_path:
                return SimpleNamespace(st_mode=mode, st_file_attributes=attributes)
            if path == good:
                pytest.fail("followed redirected ancestor")
            return original(path)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "lstat", redirected)
            with pytest.raises(ValueError, match="redirected"):
                run.local_runtime_file(good)
