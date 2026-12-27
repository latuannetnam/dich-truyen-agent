"""Append-only sample claims and native pause checkpoints for private benchmark runs."""

from datetime import UTC, datetime
from pathlib import Path
import re
from types import SimpleNamespace
from uuid import UUID

from tools.hybrid_benchmark import evidence as ev, run, workspace as ws
from tools.hybrid_benchmark.manifest import chapter_keys, guard_open
from tools.hybrid_benchmark.run import _digest, _load
from dich_truyen_agent.storage import sha256_file
from dich_truyen_agent.orchestrator.models import RunPolicy


def _registry():
    return ws._straight(ws.PROJECT_ROOT / ".tmp-bench" / ".v2113-history")


def _owner(root):
    return _digest(str(ws._straight(root)))


def _once(path, value):
    path = ws._straight(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            ev._publish(path, value)
        except FileExistsError:
            pass
    ev._same(_load(path), value)


def _sample_paths(slices):
    for key in chapter_keys(tuple(s for s in slices if s.group != "kl_dev")):
        yield ws._straight(_registry() / f"sample-{_digest(key)}.json")


def require_unused(slices):
    if any(path.exists() for path in _sample_paths(slices)):
        raise ValueError("previously opened cohort requires a new sample")


def claim_sample(root, slices, data, *, verify=False):
    # Independent chapter keys, not paths or a mutable digest of their content.
    # Overlapping replacement cohorts cannot erase a previous opening.
    claim = dict(
        owner=_owner(root),
        prepared=_digest(data),
        freeze=_digest(_load(root / "freeze.json")),
    )
    for path in _sample_paths(slices):
        if verify:
            ev._same(_load(path), claim)
        else:
            _once(path, claim)
    return _digest(claim)


def invalidate(root):
    if any(root.glob("open-*.json")) or (_registry() / _owner(root)).exists():
        _once(root / "invalidated.json", {"invalidated": True})
        _once(_registry() / _owner(root) / "invalidated.json", {"invalidated": True})


def check_history(root, slices, data):
    directory = ws._straight(_registry() / _owner(root))
    if any(root.glob("open-*.json")) and not directory.exists():
        raise ValueError("missing independent history")
    if directory.exists():
        if (directory / "invalidated.json").exists():
            raise ValueError("consumed sample")
        claim_sample(root, slices, data, verify=True)
        for path in directory.glob("*/opening.json"):
            opened = _load(path)
            ev._same(_load(root / f"open-{path.parent.name}.json"), opened)


def _fingerprint(clone):
    """Bind private stage files, native trace, policy, journal, DB and clone state."""
    return _digest(
        {
            p.relative_to(clone).as_posix(): sha256_file(ws._straight(p))
            for p in clone.rglob("*")
            if p.is_file()
        }
    )


def _policy(config):
    return RunPolicy.from_config(config).model_dump(mode="json")


def _resume(clone, config, observer, pause):
    ev._same(_fingerprint(clone), pause["clone_digest"])
    directory = clone / "reports" / "runs"
    ev._same(_load(directory / "manifest.json")["current_run_id"], config.run_id)
    trace = _load(directory / config.run_id / "run_summary.json")
    ev._same(trace["run_id"], config.run_id)
    ev._same(trace["run_policy"], _policy(config))
    if (
        trace["status"] not in ("paused", "quota_wait_5h", "running")
        or not ws._straight(directory / config.run_id / "checkpoint.sqlite").is_file()
    ):
        raise ValueError("missing resumable checkpoint")
    saved = _load(clone.parent / pause["receipt"])
    ev._same(_digest(saved), pause["receipt_digest"])
    if saved.get("branch") == "selected":
        observer.replay_calls.extend(saved["replay_calls"])
    for row in saved["rows"]:
        cid = row["chapter_id"]
        observer.attempts[cid] = pause["attempts"].get(str(cid), 0)
        if row["status"] == "completed":
            if row["local_replayed"] is True:
                observer.replayed.add(cid)
                if "replay_proof" in row:
                    observer.selected_proofs[cid] = row["replay_proof"]
            observer.artifacts[cid] = {
                k: Path(v).relative_to(clone.name).as_posix()
                for k, v in row["artifacts"].items()
            }
            observer.previous_reviews[cid] = row["tail_echo_review"]


def _identity(spec, branch, config, runtime, digest):
    return dict(
        slice_key=spec.key,
        branch=branch,
        config_digest=digest,
        runtime_digest=_digest(runtime),
        policy_digest=_digest(_policy(config)),
    )


def _opening(
    root, spec, branch, config, runtime, digest, manifest_digest, slices, data
):
    independent = spec.group != "kl_dev"
    if independent:
        cohort = claim_sample(root, slices, data)
        ledger = _registry() / _owner(root) / f"{spec.key}-{branch}"
    else:
        cohort = _digest(data)
        ledger = root / ".development" / f"{spec.key}-{branch}"
    path = ws._straight(ledger / "opening.json")
    identity = _identity(spec, branch, config, runtime, digest)
    if path.exists():
        opened = _load(path)
        ev._same(opened["identity"], identity)
        ev._same(opened["cohort"], cohort)
    else:

        def publish(event):
            ledger.mkdir(parents=True, exist_ok=True)
            ev._publish(
                path,
                dict(
                    event=event, identity=identity, cohort=cohort, run_id=config.run_id
                ),
            )

        if independent:
            guard_open(
                spec,
                branch,
                frozen_digest=digest,
                actual_digest=_digest(_load(root / "candidate.json")),
                frozen_manifest_digest=_load(root / "freeze.json")["manifest_digest"],
                actual_manifest_digest=manifest_digest,
                record_event=publish,
            )
        else:
            publish({})
        opened = _load(path)
    ev._same(str(UUID(opened["run_id"])), opened["run_id"])
    if independent:
        _once(root / f"open-{ledger.name}.json", opened)
    return ledger, opened


def _authorise(root, spec, source, slices, branch, config, frozen):
    prepared, sources, data = ev.read_manifest(root)
    if (
        slices != prepared
        or spec not in prepared
        or ws._straight(source) != sources[spec.book]
    ):
        raise ValueError("unexpected source or scope")
    ev.verify_sources([spec], sources, data)
    runtime = run._runtime_fields(config, branch)
    ev._same(runtime["revision"], ev._revision())
    if frozen:
        candidate = _load(root / "candidate.json")
        ev._same(runtime["revision"], candidate["revision"])
        ev._variant(runtime, branch, candidate)

    return runtime, data


def execute(root, spec, branch, source, slices, digest, frozen, env_file, native):
    # Direct callers must pass the same checks as run_slice before selecting
    # development or independent handling based on a caller-supplied group.
    root = ws._straight(root)
    computed = run._guard(spec, branch, source, root, frozen, slices)
    ev._same(digest, computed)
    digest = computed
    if spec.group == "kl_dev" and branch not in {"selected", "L0"}:
        raise ValueError("unsupported lifecycle development variant")
    if spec.group != "kl_dev":
        try:
            actual = ev.check_freeze(root)
        except (KeyError, OSError, TypeError):
            raise ValueError("unverified benchmark inputs") from None
        ev._same(actual, frozen)
    try:
        config = run._config(root, branch, env_file)
        runtime, data = _authorise(root, spec, source, slices, branch, config, frozen)
        ev._same(data["manifest_digest"], digest)
    except (ValueError, KeyError, OSError, TypeError):
        if frozen:
            invalidate(root)
        raise ValueError("unverified benchmark inputs") from None
    if branch == "L0":
        candidate = (
            _load(root / "candidate.json")
            if frozen
            else ev.candidate_for(
                dict(
                    runtime,
                    settings=dict(
                        runtime["settings"],
                        hybrid_quality_profile="balanced",
                        hybrid_quality_revision="balanced-v1",
                    ),
                )
            )
        )
        runtime["parity_digest"] = ev.verified_legacy_parity(root, runtime, candidate)
        if not re.fullmatch("[a-f0-9]{64}", runtime["parity_digest"]):
            raise ValueError("invalid legacy parity")
    ledger, opened = _opening(
        root, spec, branch, config, runtime, frozen, digest, slices, data
    )
    binding = dict(
        opening_digest=_digest(opened),
        config_digest=frozen,
        prepared_digest=_digest(data),
        labels_digest=_digest(data["labels"]),
    )
    config = config.model_copy(update={"run_id": opened["run_id"]})
    index = 0
    previous = None
    while ws._straight(ledger / f"step-{index}.json").exists():
        previous = _load(ledger / f"step-{index}.json")
        if not re.fullmatch(
            re.escape(spec.key) + r"-[a-z0-9_-]+", previous["directory"]
        ):
            raise ValueError("invalid clone identity")
        start = _load(ledger / f"start-{index}.json")
        for field in ("directory", "manifest_digest", "run_id"):
            ev._same(start[field], previous[field])
        ev._same(previous["run_id"], config.run_id)
        if previous["status"] != "paused":
            if previous["status"] == "completed":
                path = ws._straight(root / previous["directory"] / "summary.json")
                ev._same(_digest(_load(path)), previous["receipt_digest"])
                ev._same(
                    _digest(_load(path.parent / "manifest.json")),
                    previous["manifest_digest"],
                )
                ev._same(
                    _fingerprint(ws._straight(path.parent / spec.key)),
                    previous["clone_digest"],
                )
                return path
            raise ValueError("terminal benchmark run")
        ev._same(previous["receipt"], f"pause-{index}.json")
        index += 1
    if previous:
        clone = ws._straight(root / previous["directory"] / spec.key)
        manifest = _load(clone.parent / "manifest.json")
        ev._same(_digest(manifest), previous["manifest_digest"])
    else:
        if (ledger / "start-0.json").exists():
            raise ValueError("unsealed native attempt")
        snapshot = run._snapshot(source, root, spec, native)
        clone = ws.prepare_slice(source, root, spec, snapshot)
        manifest = run._manifest(spec, branch, clone, snapshot, config, digest, runtime)
        manifest.update(binding)
        ev._publish(clone.parent / "manifest.json", manifest)
    config = config.model_copy(update={"workspace_root": clone})
    observer = run.StageCollector(clone, spec.book)
    if previous:
        _resume(clone, config, observer, previous)
    records = ws._prefix(clone, spec.end, spec.start)
    ev._inputs(
        root,
        clone,
        spec,
        data["evidence"][spec.book],
        manifest["inputs"],
        records,
        source,
    )
    entry = dict(
        directory=clone.parent.name,
        manifest_digest=_digest(manifest),
        run_id=config.run_id,
    )
    begin = run.monotonic()
    ev._publish(
        ledger / f"start-{index}.json",
        dict(entry, started_at=datetime.now(UTC).isoformat()),
    )
    orchestrator = run.BookOrchestrator(hybrid_observer=observer)
    try:
        outcome = orchestrator.resume(clone) if previous else orchestrator.start(config)
    except (KeyboardInterrupt, InterruptedError):
        # Only an in-progress native checkpoint can continue. Never manufacture
        # a retry of a failed or completed native run.
        directory = clone / "reports" / "runs" / config.run_id
        trace = _load(directory / "run_summary.json")
        if (
            trace["status"] not in ("running", "paused", "quota_wait_5h")
            or not ws._straight(directory / "checkpoint.sqlite").is_file()
        ):
            raise
        outcome = SimpleNamespace(
            status="paused", run_id=config.run_id, error_code="interrupted"
        )
    end = datetime.now(UTC).isoformat()
    elapsed = run.monotonic() - begin
    ev._same(outcome.run_id, config.run_id)
    if outcome.status in ("paused", "completed"):
        trace = _load(clone / "reports" / "runs" / config.run_id / "run_summary.json")
        ev._same(trace["run_id"], config.run_id)
        ev._same(_digest(trace["run_policy"]), opened["identity"]["policy_digest"])
        if previous:
            prior = _load(clone.parent / previous["receipt"])
            calls = [
                run._call(inv) for inv in trace["invocations"][: len(prior["calls"])]
            ]
            # Legacy receipts can add source spans for display without
            # changing the native trace, so bind the native prefix directly.
            ev._same(_digest(calls), previous["calls_digest"])
    total = elapsed + (previous["wall_seconds"] if previous else 0)
    pauses = (
        previous["pauses"]
        + [
            dict(
                end=previous["ended_at"],
                restart=_load(ledger / f"start-{index}.json")["started_at"],
            )
        ]
        if previous
        else []
    )
    name = f"pause-{index}.json" if outcome.status == "paused" else "summary.json"
    result = run._receipt(
        clone,
        config,
        manifest,
        spec,
        branch,
        observer,
        outcome,
        total,
        name=name,
        metadata=dict(binding, variant=branch, pauses=pauses),
    )
    summary = _load(result)
    if previous:
        prior = _load(clone.parent / previous["receipt"])
        ev._same(_digest(prior), previous["receipt_digest"])
        for sealed, current in zip(prior["rows"], summary["rows"], strict=True):
            if sealed["status"] == "completed":
                ev._same(current, sealed)
    ev._publish(
        ledger / f"step-{index}.json",
        dict(
            entry,
            status=outcome.status,
            attempts=observer.attempts,
            calls_digest=_digest([run._call(i) for i in trace["invocations"]])
            if outcome.status == "paused"
            else None,
            pauses=pauses,
            ended_at=end,
            receipt=name,
            receipt_digest=_digest(summary),
            clone_digest=_fingerprint(clone),
            wall_seconds=total,
        ),
    )
    return result


def validate_terminal(
    root, spec, branch, manifest, summary, data, candidate, directory, trace
):
    """Require one completed sequence, bound to the cohort and exact native policy."""
    independent = spec.group != "kl_dev"
    frozen = _digest(candidate) if independent else None
    key = f"{spec.key}-{branch}"
    ledger = (
        _registry() / _owner(root) if independent else root / ".development"
    ) / key
    opened = _load(ledger / "opening.json")
    if independent:
        ev._same(ev.check_freeze(root), frozen)
        ev._same(_load(root / "candidate.json"), candidate)
        slices, _, prepared = ev.read_manifest(root)
        ev._same(data, prepared)
        ev._same(opened["cohort"], claim_sample(root, slices, data, verify=True))
        ev._same(_load(root / f"open-{key}.json"), opened)
    else:
        ev._same(opened["cohort"], _digest(data))
    ev._same(opened["identity"]["slice_key"], spec.key)
    ev._same(opened["identity"]["branch"], branch)
    if branch == "L0":
        ev._same(
            opened["identity"]["runtime_digest"], _digest(ev.legacy_runtime(manifest))
        )
    ev._same(opened["identity"]["config_digest"], frozen)
    ev._same(opened["run_id"], manifest["run_id"])
    ev._same(opened["identity"]["policy_digest"], _digest(trace["run_policy"]))
    for obj in (manifest, summary):
        ev._same(obj["variant"], branch)
        ev._same(obj["config_digest"], frozen)
        ev._same(obj["opening_digest"], _digest(opened))
        ev._same(obj["prepared_digest"], _digest(data))
        ev._same(obj["labels_digest"], _digest(data["labels"]))
    pauses = []
    previous = None
    for i in range(len(summary["pauses"]) + 1):
        start = _load(ledger / f"start-{i}.json")
        step = _load(ledger / f"step-{i}.json")
        for item in (start, step):
            ev._same(item["run_id"], manifest["run_id"])
            ev._same(item["manifest_digest"], _digest(manifest))
            ev._same(item["directory"], directory.name)
        if previous:
            ev._same(previous["status"], "paused")
            ev._same(
                _digest(_load(directory / f"pause-{i - 1}.json")),
                previous["receipt_digest"],
            )
            pauses.append(dict(end=previous["ended_at"], restart=start["started_at"]))
        ev._same(step["pauses"], pauses)
        previous = step
    ev._same(step["status"], "completed")
    ev._same(step["receipt_digest"], _digest(summary))
    ev._same(_fingerprint(directory / spec.key), step["clone_digest"])
    ev._same(pauses, summary["pauses"])
