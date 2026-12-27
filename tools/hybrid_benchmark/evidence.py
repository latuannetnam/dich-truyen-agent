"""Rebuild development gates from run evidence. Never authorize a raw scores file."""

from dataclasses import asdict
from datetime import datetime
import os
from functools import cache
from hashlib import sha256
import inspect
from pathlib import Path
import re
import subprocess
from uuid import UUID, uuid4

import yaml

from dich_truyen_agent.orchestrator import hybrid_prompt
from dich_truyen_agent.orchestrator.hybrid_quality import is_scene_divider_line
from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunPolicy
from dich_truyen_agent.storage import sha256_file
from tools.hybrid_benchmark import run, workspace as ws
from tools.hybrid_benchmark.prepare import read_manifest, verify_sources, SNAPS
from tools.hybrid_benchmark.run import _digest, _load, _save
from tools.hybrid_benchmark.score import _number, evaluate

BASELINE = "2daafde5c5b9d0a307662dc9e23cb6ec6e13de20"
B1 = "cd38da90a7817004e38365dc0aa7c5d00fec8f6a"
SAMPLING = dict(temperature=0.2, top_p=0.95, top_k=64, min_p=0.05)
RUNTIME = ("llama_bin", "llama_model", "llama_mtp_model", "llama_lora")
QUALITY = (
    "hybrid_quality_profile",
    "hybrid_quality_revision",
    "hybrid_chunk_threshold_explicit",
    "hybrid_chunk_target_explicit",
)


def _same(actual, expected):
    # Python equality aliases booleans and integers in untrusted JSON.
    if _digest(actual) != _digest(expected):
        raise ValueError("benchmark evidence mismatch")


def _revision():
    def git(*args):
        result = subprocess.run(
            ["git", *args], cwd=ws.PROJECT_ROOT, capture_output=True, text=True
        )
        if result.returncode:
            raise ValueError("cannot verify code revision")
        return result.stdout.strip()

    if git(
        "status",
        "--porcelain",
        "--",
        "src",
        "tests",
        "tools/hybrid_benchmark",
        "tools/clone_book_benchmark.py",
        "uv.lock",
        "pyproject.toml",
        ".harness/source",
        ".agents/agents",
        "tools/phase3_sft/holdout.py",
    ):
        raise ValueError("uncommitted benchmark code")
    return git("rev-parse", "HEAD")


@cache
def _archived_templates(revision):
    if revision not in {BASELINE, B1}:
        raise ValueError("unapproved archive")
    blob = subprocess.run(
        [
            "git",
            "show",
            f"{revision}:src/dich_truyen_agent/orchestrator/runners/llama_server.py",
        ],
        cwd=Path(__file__).parent,
        capture_output=True,
        check=False,
    )
    if blob.returncode or not blob.stdout:
        raise ValueError("missing archive")
    # Git stores LF but a Windows checkout may have CRLF.
    return {
        sha256(template).hexdigest()
        for template in (blob.stdout, blob.stdout.replace(b"\n", b"\r\n"))
    }


def candidate_for(manifest: dict) -> dict:
    """Selected configuration shared across slices. No clone, run or branch IDs."""
    settings = manifest["settings"]
    return dict(
        revision=manifest["revision"],
        endpoint_digest=manifest["endpoint_digest"],
        settings=settings,
        thresholds={
            key: settings[key]
            for key in (
                "hybrid_chunk_threshold_cjk",
                "hybrid_chunk_target_cjk",
                "hybrid_max_local_cjk",
            )
        },
        prompt_digest=sha256_file(Path(hybrid_prompt.__file__)),
        template=manifest["template"],
        file_hashes=manifest["file_hashes"],
        sampling=manifest["sampling"],
    )


def _runtime(manifest, branch, candidate, trace, archived):
    _variant(manifest, branch, candidate, archived)
    settings = manifest["settings"]
    policy = trace["run_policy"]
    _same(_digest(policy["llama_url"]), candidate["endpoint_digest"])
    required = RunPolicy.model_fields.keys()
    if archived:
        if policy.keys() == required:
            # A migrated run must explicitly preserve the original legacy defaults.
            defaults = RunPolicy(
                hybrid_quality_profile="legacy", hybrid_quality_revision="legacy-v2112"
            ).model_dump()
            for field in QUALITY:
                _same(policy[field], defaults[field])
        else:
            required = required - set(QUALITY)
    if policy.keys() != required:
        raise ValueError("unexpected trace policy schema")
    for key in required & settings.keys():
        _same(policy[key], settings[key])


def _variant(manifest, branch, candidate, archived=False):
    settings = manifest["settings"]
    expected = candidate["settings"].copy()
    if branch == "A":
        expected["engine"] = "agy"
    if archived:
        for key in QUALITY:
            expected.pop(key)
    elif branch in ("L0", "A"):
        expected.update(
            hybrid_quality_profile="legacy", hybrid_quality_revision="legacy-v2112"
        )
    _same(settings, expected)
    _same(manifest["sampling"], None if branch == "A" else SAMPLING)
    _same(
        manifest["file_hashes"],
        dict.fromkeys(RUNTIME) if branch == "A" else candidate["file_hashes"],
    )
    if archived or branch == "B1":
        if manifest["template"] not in _archived_templates(manifest["revision"]):
            raise ValueError("wrong archived template")
    else:
        _same(manifest["endpoint_digest"], candidate["endpoint_digest"])
        _same(
            manifest["template"],
            sha256_file(Path(inspect.getfile(run.hybrid.LlamaServerRunner))),
        )
    if branch == "selected":
        _same(manifest["prompt_digest"], candidate["prompt_digest"])
        _same(candidate_for(manifest), candidate)


def _costs(summary, trace, spec, branch, lengths):
    calls = [run._call(inv) for inv in trace["invocations"]]
    ids = set()
    translated = set()
    local = set()
    tokens = dict.fromkeys(lengths, 0)
    for call in calls:
        cid = call.get("chapter_id")
        backend = call["backend"]
        if (
            not isinstance(call["id"], str)
            or not call["id"]
            or call["id"] in ids
            or backend not in {"agy", "llama_server"}
            or (branch == "A" and backend != "agy")
            or (cid is not None and (type(cid) is not int or cid not in lengths))
        ):
            raise ValueError("invalid invocation")
        ids.add(call["id"])
        phase = call["phase"]
        if branch in {"L0", "A"} and phase == "chapter_translation" and cid is not None:
            call.setdefault("source_span", [0, lengths[cid]])
        if phase == "chunk_escalation" or (
            phase == "chapter_translation"
            and call.get("subphase") in (None, "translate", "chunk")
        ):
            if cid is None:
                raise ValueError("missing translation key")
            if call["status"] == "completed" or (
                branch in {"A", "selected"}
                and backend == "agy"
                and phase == "chapter_translation"
                and call["status"] == "promoted"
            ):
                translated.add(cid)
                if backend == "llama_server":
                    local.add(cid)
        if any(
            call[k] is not None and (type(call[k]) is not int or call[k] < 0)
            for k in ("input_tokens", "cached_tokens", "output_tokens")
        ):
            raise ValueError("invalid usage")
        if backend == "agy":
            if (
                any(
                    call[k] is None
                    for k in ("input_tokens", "cached_tokens", "output_tokens")
                )
                or call["cached_tokens"] > call["input_tokens"]
            ):
                raise ValueError("unmeasured agy invocation")
            # Slice-level calls (e.g. mining) charged once on the opening row.
            tokens[cid if cid is not None else spec.start] += (
                call["input_tokens"] + call["output_tokens"]
            )
    replayed = {
        r["chapter_id"] for r in summary.get("rows", []) if r.get("replay_proof")
    }
    if branch == "selected" and local | replayed != lengths.keys():
        raise ValueError("missing local invocation")
    if translated != lengths.keys() or (branch == "A" and not sum(tokens.values())):
        raise ValueError("missing translation trace")
    _same(summary["calls"], calls)
    _same(summary["totals"], run.summarize_calls(calls))
    wait = run.wait_seconds(trace)
    _same(summary["wait_seconds"], wait)
    # Native start/finish encloses translation, before replay and read-only QA.
    # The outer stopwatch includes setup and teardown, never use it as the rate.
    start = datetime.fromisoformat(trace.get("started_at") or "")
    end = datetime.fromisoformat(trace.get("finished_at") or "")
    elapsed = (end - start).total_seconds()
    last = start
    for interval in summary.get("pauses", []):
        pause = datetime.fromisoformat(interval["end"])
        restart = datetime.fromisoformat(interval["restart"])
        if not last <= pause <= restart <= end:
            raise ValueError("invalid pause interval")
        elapsed -= (restart - pause).total_seconds()
        last = restart
    wall = summary["wall_seconds"]
    if (
        not _number(wait)
        or not _number(wall)
        or start.tzinfo is None
        or end.tzinfo is None
        or wall < elapsed
        or elapsed <= wait
        or not _number(summary["replay_seconds"])
    ):
        raise ValueError("missing operational time")
    # No chapter timer in historical records. Equal shares preserve exact slice
    # and group costs. Replay was measured separately after the wall interval.
    return tokens, (elapsed - wait) / len(lengths)


def _artifacts(
    directory, spec, row, final, trace, *, raw=None, replay_calls=(), predecessor=None
):
    cid = row["chapter_id"]
    artifacts = row["artifacts"]
    if (
        not artifacts.keys() <= {"final", "normalized", "local"}
        or row["local_status"] not in {"complete", "not_measured", "local_failed"}
        or (row["local_status"] == "complete") != ("local" in artifacts)
    ):
        raise ValueError("inconsistent local evidence")
    hashes = {}
    for stage, name in artifacts.items():
        prefix = f"{spec.key}/private/{spec.book}/{cid}/attempt-"
        if not re.fullmatch(re.escape(prefix) + r"[0-9]+-" + stage + r"\.txt", name):
            raise ValueError("wrong artifact path")
        path = ws._straight(directory / name)
        if not path.read_text(encoding="utf8").strip():
            raise ValueError("empty product")
        hashes[stage] = sha256_file(path)
    if hashes["final"] != sha256_file(final) and (
        directory / artifacts["final"]
    ).read_text(encoding="utf8") != final.read_text(encoding="utf8"):
        raise ValueError("artifact differs from promotion")
    if row["branch"] == "selected":
        local = artifacts["local"]
        proof = _load((directory / local).with_suffix(".json"))
        native = [
            inv
            for inv in trace["invocations"]
            if inv.get("chapter_id") == cid
            and inv.get("attempt_id")
            and inv.get("phase") in ("chapter_translation", "chunk_escalation")
        ]
        replayed = row.get("local_replayed", False)
        if (
            not native
            or type(replayed) is not bool
            or artifacts["final"] != local.removesuffix("local.txt") + "final.txt"
            or (not replayed and hashes["local"] != hashes["final"])
            or (replayed and ("normalized" not in hashes or "replay_proof" not in row))
        ):
            raise ValueError("unproven selected local stage")
        attempt = proof["attempt_id"]
        if str(UUID(attempt)) != attempt or not any(
            i["attempt_id"] == attempt for i in native
        ):
            raise ValueError("unproven selected local stage")
        expected = dict(
            run_id=trace["run_id"],
            chapter_id=cid,
            attempt_id=attempt,
            artifact=local,
            sha256=hashes["local"],
        )
        calls = [i for i in native if i["attempt_id"] == attempt]
        if not replayed and (
            native[-1]["attempt_id"] != attempt
            or any(i["backend"] != "llama_server" or i.get("agy_tail") for i in calls)
        ):
            raise ValueError("unproven selected local stage")
        if "normalized" in hashes:
            if (
                artifacts["normalized"]
                != local.removesuffix("local.txt") + "normalized.txt"
            ):
                raise ValueError("wrong normalized attempt")
            expected.update(
                normalized_sha256=hashes["normalized"],
                policy_digest=_digest(trace["run_policy"]),
                source_digest=sha256(raw.encode()).hexdigest(),
                stage_attempt_id=attempt,
            )
            for key in ("style_digest", "glossary_digest", "tail_digest"):
                if not re.fullmatch("[a-f0-9]{64}", proof[key]):
                    raise ValueError("invalid replay inputs")
                expected[key] = proof[key]
            if predecessor is not None:
                prior = ws._straight(predecessor).read_text(encoding="utf8")
                _same(
                    expected["tail_digest"],
                    _digest(hybrid_prompt.accepted_tail(prior, chapter_boundary=True)),
                )
                _same(
                    expected["style_digest"],
                    _digest(
                        ws._read(ws._straight(directory / spec.key / "style.yaml"))
                    ),
                )
            slot = expected["slot"] = proof["slot"]
            if type(slot) is not int or slot <= 0:
                raise ValueError("invalid local slot")
            if replayed:
                replay = row["replay_proof"]
                calls = [i for i in replay_calls if i["chapter_id"] == cid]
                stage = expected["stage_attempt_id"] = replay["stage_attempt_id"]
                events = replay["decisions"]
                if (
                    not any(i["backend"] == "agy" for i in native)
                    or str(UUID(stage)) != stage
                    or stage in {i["attempt_id"] for i in native}
                    or not _number(replay["seconds"])
                    or not events
                    or events[-1]["step"] != "assemble"
                    or events[-1]["decision_after"] not in {"PASS", "REVIEW"}
                    or any(
                        e["attempt_id"] != stage
                        or e["chapter_id"] != cid
                        or e["route"] not in {"local", "deterministic"}
                        for e in events
                    )
                    or [e["invocation_id"] for e in events if "invocation_id" in e]
                    != [i["id"] for i in calls]
                    or any(
                        i["backend"] != "llama_server"
                        or i["phase"] != "chapter_translation"
                        or i["subphase"] not in {"translate", "chunk", "local_repair"}
                        or i["attempt_id"] != stage
                        or i["agy_tail"] is not False
                        for i in calls
                    )
                ):
                    raise ValueError("invalid local replay")
                _same(
                    replay,
                    dict(
                        {
                            k: v
                            for k, v in expected.items()
                            if k not in ("artifact", "sha256", "normalized_sha256")
                        },
                        calls_digest=_digest(calls),
                        seconds=replay["seconds"],
                        decisions=events,
                    ),
                )
            if any(i["slot_context"]["effective"] != slot for i in calls):
                raise ValueError("changed slot context")
            expected["ranges"] = proof["ranges"]
            cursor = 0
            for index, (start, end) in enumerate(proof["ranges"]):
                if (
                    not all(map(is_scene_divider_line, raw[cursor:start].splitlines()))
                    or not cursor <= start < end <= len(raw)
                    or not any(
                        i["range"] == [start, end]
                        and i["chunk_index"] == index
                        and i["status"] == "completed"
                        and i["subphase"] in ("chunk", "translate")
                        for i in calls
                    )
                ):
                    raise ValueError("invalid local ranges")
                cursor = end
            if cursor != len(raw):
                raise ValueError("missing local ranges")
        if not any(
            i["backend"] == "llama_server"
            and i["status"] == "completed"
            and i.get("subphase") in (None, "translate", "chunk")
            for i in calls
        ):
            raise ValueError("unproven selected local stage")
        _same(proof, expected)
    return hashes


def _inputs(root, clone, spec, source, inputs, records, source_dir):
    snap = source["snapshots"][spec.snapshot]
    predecessor = source["predecessors"][spec.key]
    reconstructed = snap.get("reconstruct") is True
    stop_hash = None
    if reconstructed:
        path = ws._straight(root / _load(root / "seed.json")["snapshot"])
        if not path.is_relative_to(root) or path.name != spec.snapshot:
            raise ValueError("wrong seed")
        seed = ws._read(ws._straight(path.parent / "seed-evidence.yaml"))
        if (
            seed["book"] != spec.book
            or seed["glossary"] != sha256_file(path)
            or seed["translations"]
            != [row["translation"]["sha256"] for row in records[:3]]
            or seed["raw"] != [row["raw"]["sha256"] for row in records[:3]]
        ):
            raise ValueError("stale reconstructed seed")
        stop = ws._straight(path.parent / ws.STOP_LIST)
        stop_hash = sha256_file(stop) if stop.is_file() else None
        _same(seed["stop_list"], stop_hash)
        predecessor = seed["translations"][-1]
        snap = {"sha256": seed["glossary"]}
    else:
        name = (
            "chapter-0003.yaml" if spec.snapshot == "seed-0003.yaml" else spec.snapshot
        )
        path = ws._straight(source_dir / SNAPS / name)
    _same(sha256_file(path), snap["sha256"])
    # Mirror prepare_slice: normal clones dump the filtered snapshot in insertion
    # order with no stop-list. Reconstructed seed clones sort and copy seed stops.
    filtered = ws._filter_glossary_for_start_chapter(ws._read(path), spec.start)
    initial = yaml.safe_dump(filtered, allow_unicode=True, sort_keys=reconstructed)
    _same(
        inputs["glossary"],
        sha256(initial.replace("\n", os.linesep).encode()).hexdigest(),
    )
    _same(inputs["stop_list"], stop_hash)
    if (
        inputs["snapshot"] != snap["sha256"]
        or inputs["style"] != source["files"]["style.yaml"]
        or inputs["style"] != sha256_file(ws._straight(clone / "style.yaml"))
        or inputs["predecessor"] != predecessor
        or records[spec.predecessor - 1]["translation"]["sha256"] != predecessor
        or inputs["raw"]
        != [source["raw"][str(i)] for i in range(spec.start, spec.end + 1)]
        or inputs["raw"] != [row["raw"]["sha256"] for row in records[spec.start - 1 :]]
    ):
        raise ValueError("wrong initial state")


def legacy_runtime(manifest):
    return {
        key: manifest[key]
        for key in (
            "revision",
            "settings",
            "endpoint_digest",
            "template",
            "sampling",
            "file_hashes",
            "prompt_digest",
            "parity_digest",
        )
    }


def _trace_files(trace, candidate, *, measure=True):
    # Neither the proposal nor the run trace is an authority to open paths.
    config = run.configured_runtime()
    for key in RUNTIME:
        _same(trace["run_policy"][key], getattr(config, key))
    if measure:
        _measure_files(config, candidate)


def _measure_files(config, candidate):
    for key in RUNTIME:
        value = getattr(config, key)
        _same(
            sha256_file(run.local_runtime_file(value)) if value is not None else None,
            candidate["file_hashes"][key],
        )


def verified_legacy_parity(root, manifest, candidate):
    """Rebuild proof from a pinned development receipt and an offline comparison."""
    from tools.hybrid_benchmark import parity

    try:
        revision = _revision()
        _same(revision, candidate["revision"])
        _same(revision, manifest["revision"])
        _same(candidate_for(candidate), candidate)
        _variant(manifest, "L0", candidate)
        _same(manifest["prompt_digest"], None)
        _same(candidate["template"], manifest["template"])
        _same(candidate["sampling"], SAMPLING)
        settings = candidate["settings"]
        _same(settings["hybrid_quality_profile"], "balanced")
        _same(settings["hybrid_quality_revision"], "balanced-v1")
        config = OrchestratorConfig(workspace_root=root, **settings)
        _same(
            config.model_dump(
                mode="json", exclude={"workspace_root", "run_id", "llama_url", *RUNTIME}
            ),
            settings,
        )
        _same(settings["engine"], "hybrid")
        _same(settings["start_at"], "translate")
        _same(settings["stop_after"], "translate")
        if candidate["file_hashes"].keys() != set(RUNTIME):
            raise ValueError("unexpected runtime files")
        for key in RUNTIME:
            value = candidate["file_hashes"][key]
            if key == "llama_lora" and value is None:
                continue
            if not re.fullmatch("[0-9a-f]{64}", value):
                raise ValueError("bad runtime digest")
        slices, sources, data = read_manifest(root)
        name = _load(root / "legacy-archive.json")["receipt"]
        dev = [spec for spec in slices if spec.group == "kl_dev"]
        verify_sources(dev, sources, data)
        pending = {(spec.key, "L0"): spec for spec in dev}
        _, archive = validate_receipt(
            root, name, pending, data, candidate, archive_only=True
        )
        fixture = parity.compare(revision)
        if not re.fullmatch("[0-9a-f]{64}", fixture):
            raise ValueError("invalid fixture digest")
        _same(_revision(), revision)
        return _digest([candidate, archive, fixture])
    except (
        ValueError,
        TypeError,
        OSError,
        KeyError,
        AttributeError,
        IndexError,
        subprocess.SubprocessError,
        yaml.YAMLError,
    ) as exc:
        raise ValueError("legacy parity missing or mismatched") from exc


def validate_receipt(root, name, pending, data, candidate, *, archive_only=False):
    """Consume exactly one expected branch/slice and return proven operational rows."""
    if not re.fullmatch(r"[a-z0-9_-]+/summary\.json", name):
        raise ValueError("invalid receipt path")
    path = ws._straight(root / name)
    directory = path.parent
    summary = _load(path)
    manifest = _load(directory / "manifest.json")
    branch = summary["branch"]
    spec = pending.pop((summary["slice_key"], branch))
    if spec.group != "kl_dev" and branch not in {"A", "L0", "selected"}:
        raise ValueError("invalid independent variant")
    clone = ws._straight(directory / spec.key)
    run_id = summary["run_id"]
    archived = (
        spec.group == "kl_dev"
        and branch in {"A", "L0"}
        and manifest["revision"] == BASELINE
    )
    if archive_only and (not archived or branch != "L0"):
        raise ValueError("expected historical L0")
    revision = BASELINE if archived else B1 if branch == "B1" else candidate["revision"]
    if (
        not directory.name.startswith(spec.key + "-")
        or str(UUID(run_id)) != run_id
        or summary["book_slug"] != spec.book
        or summary["group"] != spec.group
        or manifest["revision"] != revision
        or manifest["branch"] != branch
        or manifest["run_id"] != run_id
        or manifest.get("variant", branch if archived or branch == "B1" else None)
        != branch
        or manifest["manifest_digest"] != data["manifest_digest"]
        or summary["manifest_digest"] != data["manifest_digest"]
        or summary["input_digest"] != manifest["input_digest"]
        or manifest["input_digest"] != _digest(manifest["inputs"])
        or summary.get("status", "completed" if archived else None) != "completed"
        or summary.get("trace_available", archived) is not True
        or summary.get("error_code") is not None
        or (directory / "failure.json").exists()
        or (branch == "B1" and manifest.get("comparison") != "operational_fresh_mining")
    ):
        raise ValueError("incomplete or misbound receipt")
    _same(manifest["slice"], asdict(spec))
    if summary.get("variant", branch) != branch:
        raise ValueError("misbound variant")
    trace = _load(clone / "reports" / "runs" / run_id / "run_summary.json")
    if (
        trace["run_id"] != run_id
        or trace["status"] != "completed"
        or trace["start_at"] != "translate"
        or trace["stop_after"] != "translate"
        or trace.get("error_code") is not None
    ):
        raise ValueError("invalid trace")
    _runtime(manifest, branch, candidate, trace, archived)
    if branch == "selected" or (branch == "L0" and not archived):
        _trace_files(trace, candidate, measure=False)
    if archive_only:
        _trace_files(trace, candidate)
        if "endpoint_digest" in manifest:
            _same(manifest["endpoint_digest"], candidate["endpoint_digest"])
    if (
        spec.group != "kl_dev"
        or branch == "selected"
        or (branch == "L0" and not archived)
    ):
        from tools.hybrid_benchmark.lifecycle import validate_terminal

        validate_terminal(
            root, spec, branch, manifest, summary, data, candidate, directory, trace
        )
    elif summary.get("pauses"):
        raise ValueError("unsealed pauses")
    parity = None
    if branch == "L0" and not archived:
        parity = verified_legacy_parity(root, manifest, candidate)
        if not re.fullmatch("[a-f0-9]{64}", parity):
            raise ValueError("invalid legacy parity")
        _same(manifest["parity_digest"], parity)
    records = ws._prefix(clone, spec.end, spec.end + 1)
    _inputs(
        root,
        clone,
        spec,
        data["evidence"][spec.book],
        manifest["inputs"],
        records,
        Path(data["sources"][spec.book]),
    )
    if branch == "selected":
        proofs = {
            r["chapter_id"]: r["replay_proof"]
            for r in summary["rows"]
            if "replay_proof" in r
        }
        replay_calls = summary.get("replay_calls", [])
        native_ids = {i["id"] for i in trace["invocations"]}
        if (
            any(
                i["chapter_id"] not in proofs or i["id"] in native_ids
                for i in replay_calls
            )
            or len({i["id"] for i in replay_calls}) != len(replay_calls)
            or any(
                bool(r.get("local_replayed")) != ("replay_proof" in r)
                for r in summary["rows"]
            )
            or sum(p["seconds"] for p in proofs.values()) != summary["replay_seconds"]
        ):
            raise ValueError("unproven selected local stage")
    qa = run._qa_counts(clone, spec)
    rows = []
    lengths = {}
    for row, record in zip(summary["rows"], records[spec.start - 1 :], strict=True):
        cid = record["chapter_id"]
        raw = (clone / record["raw"]["canonical_path"]).read_text(encoding="utf8")
        lengths[cid] = len(raw)
        if (
            row["book_slug"] != spec.book
            or type(row["chapter_id"]) is not int
            or row["chapter_id"] != cid
            or row["branch"] != branch
            or row.get("status", "completed" if archived else None) != "completed"
            or type(row["raw_cjk"]) is not int
            or row["raw_cjk"] <= 0
            or row["raw_cjk"] != run.hybrid.count_cjk_chars(raw)
            or (branch == "selected" and row["local_status"] != "complete")
        ):
            raise ValueError("incomplete chapter")
        hashes = _artifacts(
            directory,
            spec,
            row,
            clone / record["translation"]["canonical_path"],
            trace,
            raw=raw,
            replay_calls=summary.get("replay_calls", []),
            predecessor=(clone / records[cid - 2]["translation"]["canonical_path"])
            if cid > 1 and branch == "selected" and "normalized" in row["artifacts"]
            else None,
        )
        rows.append(
            dict(
                book_slug=spec.book,
                chapter_id=cid,
                branch=branch,
                raw_cjk=row["raw_cjk"],
                local_status=row["local_status"],
                input_digest=manifest["input_digest"],
                manifest_digest=manifest["manifest_digest"],
                run_id=run_id,
                artifacts=hashes,
                labels_digest=_digest(data["labels"]),
                receipt=name,
                paths={
                    stage: (directory / path).relative_to(root).as_posix()
                    for stage, path in row["artifacts"].items()
                },
                raw_path=(clone / record["raw"]["canonical_path"])
                .relative_to(root)
                .as_posix(),
                raw_hash=record["raw"]["sha256"],
                warnings=qa[cid].get("warning", 0),
                errors=qa[cid].get("error", 0),
                label=next(
                    (
                        r["label"]
                        for r in data["labels"]
                        if r["book_slug"] == spec.book and r["chapter_id"] == cid
                    ),
                    "prose",
                ),
            )
        )
    tokens, seconds = _costs(summary, trace, spec, branch, lengths)
    for row in rows:
        row.update(
            agy_tokens=tokens[row["chapter_id"]],
            active_seconds=seconds,
            operational_ok=trace["status"] == "completed"
            and row["chapter_id"] in tokens
            and seconds > 0,
            counts=dict(
                summary["totals"],
                wait_seconds=summary["wait_seconds"],
                replay_seconds=summary["replay_seconds"],
            )
            if row["chapter_id"] == spec.start
            else None,
        )
    return rows, _digest([manifest, summary, trace, rows, parity])


def verified_reviews(root, rows, receipts, scope="dev"):
    from tools.hybrid_benchmark import grading

    reviews, digest = grading.verify(root, rows, receipts, scope)
    tests = grading.regressions(_revision())
    for row in rows:
        row["regressions_ok"] = tests["exit_code"] == 0 and tests["passed"] > 0
    return reviews, _digest([digest, tests])


def _development_inputs(root, candidate):
    slices, sources, data = read_manifest(root)
    specs = [s for s in slices if s.group == "kl_dev"]
    proposal = _load(root / "proposal.json")
    _same(proposal["candidate"], candidate)
    settings = candidate["settings"]
    config = OrchestratorConfig(workspace_root=root, **settings)
    _same(
        config.model_dump(
            mode="json", exclude={"workspace_root", "run_id", "llama_url", *RUNTIME}
        ),
        settings,
    )
    if (
        proposal["prepared_digest"] != _digest(data)
        or candidate["revision"] != _revision()
        or settings["start_at"] != "translate"
        or settings["stop_after"] != "translate"
        or settings["engine"] != "hybrid"
        or settings["hybrid_quality_revision"] != "balanced-v1"
        or settings["hybrid_quality_profile"] != "balanced"
        or candidate["file_hashes"].keys() != set(RUNTIME)
        or (
            candidate["file_hashes"]["llama_lora"] is not None
            and not re.fullmatch("[a-f0-9]{64}", candidate["file_hashes"]["llama_lora"])
        )
        or any(
            not re.fullmatch("[0-9a-f]{64}", candidate["file_hashes"][key])
            for key in RUNTIME[:3]
        )
    ):
        raise ValueError("stale or incomplete candidate")
    verify_sources(specs, sources, data)
    pending = {(s.key, b): s for s in specs for b in ("A", "L0", "B1", "selected")}
    rows, receipts = _collect(root, pending, proposal["receipts"], data, candidate)
    return rows, receipts, slices, data, proposal


def _collect(root, pending, names, data, candidate):
    receipts = {}
    runs = set()
    inputs = {}
    rows = []
    for name in names:
        batch, digest = validate_receipt(root, name, pending, data, candidate)
        receipts[name] = digest
        run_id = batch[0]["run_id"]
        if run_id in runs:
            raise ValueError("reused run")
        runs.add(run_id)
        for row in batch:
            key = (row["book_slug"], row["chapter_id"])
            if inputs.setdefault(key, row["input_digest"]) != row["input_digest"]:
                raise ValueError("unpaired inputs")
            if row["branch"] != "B1":
                rows.append(row)
    if pending:
        raise ValueError("missing benchmark branch")
    return rows, receipts


def _apply_reviews(rows, reviews):
    for row in rows:
        trial = row["branch"] == "selected"
        products = reviews.pop((row["book_slug"], row["chapter_id"], row["branch"]))
        if products.keys() != (row["artifacts"].keys() if trial else {"final"}):
            raise ValueError("unpaired review")
        row.update(products)
    if reviews:
        raise ValueError("unexpected review")


def _report(rows, slices):
    result = evaluate(rows, slices)
    result["timing"] = dict(
        slice="native_trace_minus_wait",
        chapter="allocated_equal_share",
        historical="unavailable",
    )
    for metric in (
        "cjk_per_second",
        "baseline_cjk_per_second",
        "throughput_ratio",
        "cost_ratio",
    ):
        result["historical"][metric] = None
    for field in (
        "agy_tokens",
        "reference_agy_tokens",
        "active_seconds",
        "baseline_seconds",
    ):
        result["historical"][field] = None
    for spec in slices:
        report = result["slices"][spec.key]
        report["counters"] = {
            r["branch"]: r["counts"]
            for r in rows
            if r["book_slug"] == spec.book
            and r["chapter_id"] == spec.start
            and r.get("counts")
        }
    return result


def _scored_dev(root, candidate):
    rows, receipts, slices, data, proposal = _development_inputs(root, candidate)
    reviews, review_digest = verified_reviews(root, rows, receipts)
    _apply_reviews(rows, reviews)
    result = _report(rows, slices)
    if not result["groups"]["kl_dev"]["passed"] or not re.fullmatch(
        "[a-f0-9]{64}", review_digest
    ):
        raise ValueError("development gate failed")
    freeze = dict(
        config_digest=_digest(candidate),
        prepared_digest=_digest(data),
        manifest_digest=data["manifest_digest"],
        labels_digest=_digest(data["labels"]),
        proposal_digest=_digest(proposal),
        receipts=receipts,
        scores_digest=_digest(rows),
        review_digest=review_digest,
    )
    return result, freeze, rows


def development(root, candidate):
    result, freeze, _ = _scored_dev(root, candidate)
    return result, freeze


def _independent_inputs(root, candidate):
    from tools.hybrid_benchmark import lifecycle
    from tools.hybrid_benchmark.score import BRANCHES

    _same(check_freeze(root), _digest(candidate))
    slices, _, data = read_manifest(root)
    pending = {
        (spec.key, branch): spec
        for spec in slices
        if spec.group != "kl_dev"
        for branch in BRANCHES
    }
    expected = {f"open-{key}-{branch}.json" for key, branch in pending}
    if {p.name for p in root.glob("open-*.json")} != expected:
        raise ValueError("missing or unexpected opening")
    names = []
    for key, branch in pending:
        ledger = lifecycle._registry() / lifecycle._owner(root) / f"{key}-{branch}"
        directory = _load(ledger / "start-0.json")["directory"]
        names.append(f"{directory}/summary.json")
    rows, receipts = _collect(root, pending, names, data, candidate)
    return rows, receipts, slices


def prepare_reviews(root, candidate, group):
    from tools.hybrid_benchmark import grading

    if group == "kl_dev":
        rows, receipts, *_ = _development_inputs(root, candidate)
        return grading.prepare(root, rows, receipts)
    rows, receipts, _ = _independent_inputs(root, candidate)
    return grading.prepare(root, rows, receipts, "eval")


def evaluate_all(root, candidate):
    rows, receipts, slices = _independent_inputs(root, candidate)
    _, freeze, dev = _scored_dev(root, candidate)
    _same(_load(root / "freeze.json"), freeze)
    if {r["run_id"] for r in dev}.intersection(r["run_id"] for r in rows):
        raise ValueError("reused development run")
    reviews, digest = verified_reviews(root, rows, receipts, "eval")
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("invalid review binding")
    _apply_reviews(rows, reviews)
    _same(check_freeze(root), _digest(candidate))
    result = _report(dev + rows, slices)
    result.update(
        candidate_digest=_digest(candidate),
        freeze_digest=_digest(freeze),
        development_review_digest=freeze["review_digest"],
        independent_review_digest=digest,
    )
    if result["coverage"] != 39:
        raise ValueError("incomplete release evaluation")
    return result


def _publish(path, value):
    # Exclusive atomic creation. A crash can leave only an ignored temporary
    # file, never a half-written public candidate or commit marker.
    staged = _save(path.with_name(f".{path.name}-{uuid4().hex}.tmp"), value)
    try:
        if os.name == "nt":
            staged.rename(path)  # Windows refuses to replace an existing destination
        else:
            path.hardlink_to(staged)
    finally:
        staged.unlink(missing_ok=True)


def freeze_candidate(root: Path, candidate: dict) -> str:
    root = ws._straight(root)
    marker = ws.check_target(ws.PROJECT_ROOT / "books", root, root / "freeze.json")
    target = ws._straight(root / "candidate.json")
    retry = target.exists()
    if retry:
        _same(_load(target), candidate)
    if any(root.glob("open-*.json")) or (root / "invalidated.json").exists():
        raise ValueError("prior opening")
    from tools.hybrid_benchmark.lifecycle import require_unused

    slices, sources, data = read_manifest(root)
    require_unused(slices)
    _, freeze = development(root, candidate)
    _verify_materials(root, slices, sources, data, candidate)
    if not retry:
        _publish(target, candidate)
    _same(_load(target), candidate)
    _publish(marker, freeze)
    return freeze["config_digest"]


def _verify_materials(root, slices, sources, data, candidate):
    from tools.hybrid_benchmark.prepare import _evidence

    for book in {s.book for s in slices}:
        _same(
            _evidence(sources[book], [s for s in slices if s.book == book]),
            data["evidence"][book],
        )
    _measure_files(run.configured_runtime(), candidate)


def check_freeze(root: Path) -> str:
    root = ws._straight(root)
    ws.check_target(ws.PROJECT_ROOT / "books", root, root / "check-freeze")
    if (root / "invalidated.json").exists():
        raise ValueError("invalidated benchmark")
    from tools.hybrid_benchmark import lifecycle

    try:
        _, expected = development(root, _load(root / "candidate.json"))
        _same(_load(root / "freeze.json"), expected)
        slices, sources, data = read_manifest(root)
        verify_sources(slices, sources, data)
        _verify_materials(root, slices, sources, data, _load(root / "candidate.json"))
        lifecycle.check_history(root, slices, data)
    except (
        ValueError,
        OSError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        yaml.YAMLError,
    ):
        lifecycle.invalidate(root)
        raise
    return expected["config_digest"]
