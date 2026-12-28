"""Private, sequential development probes. No acceptance or selection receipts."""

from contextlib import contextmanager
from dataclasses import replace
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

import yaml
from dich_truyen_agent.orchestrator import hybrid, hybrid_glossary
from dich_truyen_agent.orchestrator.runners.llama_server import LlamaServerManager
from tools.hybrid_benchmark import run, workspace as ws
from tools.hybrid_benchmark.evidence import _revision
from tools.hybrid_benchmark.manifest import default_slices
from tools.hybrid_benchmark.prepare import read_manifest, verify_sources, SNAPS


class ScreenBlocked(ValueError):
    """Non-sensitive benchmark reason suitable for a private failure receipt."""


ARMS = {
    "B2a": ("before", "after"),
    "B2b": ("base", "names", "note", "craft"),
    "B2c": ("legacy", "fixed", "adaptive"),
    "B2d": ("base", "extras"),
}


def targets(slices):
    if slices != default_slices():
        raise ScreenBlocked("unexpected screen manifest")
    return [
        (
            next(s for s in slices if s.group == "kl_dev" and s.start <= cid <= s.end),
            cid,
        )
        for cid in (5, 84, 1081)
    ]


def _clone(source, root, spec, snapshot):
    if snapshot.name != "seed-0003.yaml":
        return ws.prepare_slice(source, root, spec, snapshot)
    # Let prepare_slice validate and install the entire reconstructed seed.
    # Restore only the independently verified historical translation of chapter 4.
    if spec.start != 5:
        raise ScreenBlocked("unexpected seed range")
    clone = ws.prepare_slice(source, root, replace(spec, start=4), snapshot)
    record = ws._prefix(source, 5, 5)[3]["translation"]
    rel = record["canonical_path"]
    with ws._straight(clone / rel).open("xb") as out:
        out.write(ws._straight(source / rel).read_bytes())
    state = ws._read(clone / "state.yaml")
    state["chapters"][3]["translation"] = record
    (clone / "state.yaml").write_text(
        yaml.safe_dump(state, allow_unicode=True), encoding="utf8"
    )
    ws._prefix(clone, 5, 5)
    ws._gate(clone)
    return clone


def _plans(arm, raw, ctx, cfg, *, tone):
    if arm == "legacy":
        state = hybrid.BalancedChapter(ctx.chapter_id, raw, ctx, {"tone": tone})
        chunks = (
            hybrid.split_chapter_into_semantic_chunks(raw, target_cjk=4000)
            if hybrid.count_cjk_chars(raw) > 6500
            else [raw]
        )
        return hybrid._initial_ranges(state, chunks)
    if arm == "fixed":
        cfg = cfg.model_copy(
            update=dict(
                hybrid_chunk_threshold_explicit=True,
                hybrid_chunk_target_explicit=True,
                hybrid_chunk_threshold_cjk=2000,
                hybrid_chunk_target_cjk=2000,
            )
        )
    return _plan_chapter(raw, ctx, cfg, tone=tone)


_plan_chapter = hybrid.plan_chapter


def _paired(branch, arm, state, *, slot, cjk, terms, **region):
    if branch == "B2a":
        measured, planned = run.plan_prompt(slot=slot, cjk=cjk, terms=terms, **region)
        before, after = run.b2a_pair(measured)
        if not planned.fits or run.prompt_tokens(before) != planned.prompt:
            raise ScreenBlocked("unpaired placement budget")
        return (before if arm == "before" else after), planned, run._digest(after)
    prompts = run.b2b_prompts(ctx=state.ctx, **region)
    # One output limit across all arms. Never silently prune one variant alone.
    costs = {key: run.prompt_tokens(row["messages"]) for key, row in prompts.items()}
    shared = run.budget(slot, max(costs.values()), cjk, len(region["raw"]))
    if not shared.fits:
        raise ScreenBlocked("unpaired prompt budget")
    return (
        prompts[arm]["messages"],
        replace(shared, prompt=costs[arm]),
        run._digest(prompts),
    )


@contextmanager
def experiment(branch, arm, reference, regions, pins):
    """Process-local adapters for a single sequential native orchestrator."""
    pipe = hybrid.HybridTranslationPipeline
    original = pipe._run_balanced_chunk
    start = LlamaServerManager.start
    paired = branch in ("B2a", "B2b")
    first = arm == ARMS[branch][0]

    def pin(key, value):
        if pins.setdefault(key, value) != value:
            raise ScreenBlocked("screen runtime drift")

    def cold(manager):
        cmd = manager.build_command()
        if "-md" not in cmd:
            raise ScreenBlocked("missing MTP launch argument")
        pin("command", run._digest(cmd))
        start(manager)
        if not manager.owned_process:
            raise ScreenBlocked("existing server cannot guarantee a cold cache")

    def chunk(self, part, state):
        pin("slot", state.slot)
        if isinstance(self.llama_runner, hybrid.LlamaServerRunner):
            if not self.llama_manager.owned_process or "command" not in pins:
                raise ScreenBlocked("missing owned server")
            bias = self.llama_runner._ensure_cjk_logit_bias()
            if not bias:
                raise ScreenBlocked("missing CJK bias")
            pin("bias", run._digest(bias))
        i = len(regions)
        span = [part.start, part.end]
        if paired:
            key = (
                span,
                part.continuation,
                run._digest(state.ctx.model_dump(mode="json")),
                run._digest(state.style),
            )
            if first:
                reference.append([key, state.tail, None])
            elif i >= len(reference) or key != reference[i][0]:
                raise ScreenBlocked("screen region mismatch")
            elif part.continuation:
                state.tail = reference[i][1]
            elif state.tail != reference[i][1]:
                raise ScreenBlocked("screen predecessor drift")
        row = dict(
            attempts=[],
            source_span=span,
            source_length=len(state.raw),
            tail_digest=run._digest(state.tail),
            boundary_reason=part.reason,
            boundary_after=[part.boundary_after.start, part.boundary_after.end]
            if part.boundary_after
            else None,
        )
        regions.append(row)

        def prompt(**kwargs):
            if paired:
                messages, planned, pair_digest = _paired(branch, arm, state, **kwargs)
                if first:
                    reference[i][2] = pair_digest
                elif pair_digest != reference[i][2]:
                    raise ScreenBlocked("paired rendering drift")
                row["pair_digest"] = pair_digest
            else:
                messages, planned = run.plan_prompt(**kwargs)
            row.update(
                prompt_digest=run._digest(messages), max_tokens=planned.max_tokens
            )
            return messages, planned

        translate = self.llama_runner.translate_balanced

        def measured(**kwargs):
            if paired and (
                row.get("prompt_digest") != run._digest(kwargs["messages"])
                or row.get("max_tokens") != kwargs["max_tokens"]
            ):
                raise ScreenBlocked("unpaired local request")
            try:
                result = translate(**kwargs)
            except Exception:
                row["attempts"].append("failed")
                raise
            row["attempts"].append("returned")
            stage = run.record_stage(
                self.workspace_root,
                "kiem-lai",
                state.cid,
                f"before-{i}",
                result.content,
            )
            row["before"] = stage.relative_to(self.workspace_root.parent).as_posix()
            tokens = result.prompt_tokens
            cached = result.cached_tokens
            details = (result.raw_usage or {}).get("prompt_tokens_details") or {}
            if type(tokens) is not int or tokens <= 0:
                tokens = None
            if (
                not tokens
                or type(cached) is not int
                or not 0 <= cached <= tokens
                or (
                    not cached
                    and (
                        type(details.get("cached_tokens")) is not int
                        or details["cached_tokens"] != 0
                    )
                )
            ):
                cached = None
            row.update(
                input_tokens=tokens,
                cached_tokens=cached,
                cache_hit_ratio=cached / tokens if cached is not None else None,
            )
            return result

        with (
            patch.object(hybrid, "plan_prompt", prompt),
            patch.object(self.llama_runner, "translate_balanced", measured),
        ):
            outcome = original(self, part, state)
        if outcome.action == "accept":
            stage = run.record_stage(
                self.workspace_root,
                "kiem-lai",
                state.cid,
                f"accepted-{i}",
                outcome.text,
            )
            row["accepted"] = stage.relative_to(self.workspace_root.parent).as_posix()
        row["action"] = outcome.action
        return outcome

    def plan(*args, **kwargs):
        return _plans(arm if branch == "B2c" else "adaptive", *args, **kwargs)

    rare = hybrid_glossary.rare_name_candidates
    with (
        patch.object(pipe, "_run_balanced_chunk", chunk),
        patch.object(hybrid, "plan_chapter", plan),
        patch.object(LlamaServerManager, "start", cold),
        patch.object(
            hybrid_glossary,
            "rare_name_candidates",
            (lambda *a, **kw: []) if branch == "B2d" and first else rare,
        ),
    ):
        yield


class ScreenCollector(run.StageCollector):
    mining = None

    def __call__(self, event, pipe, **data):
        super().__call__(event, pipe, **data)
        if event == "chapter":
            self.mining = dict(pipe.hs.get("glossary_windows_mined", {}))
        if (
            event == "call"
            and (result := data.get("res")) is not None
            and (usage := data["inv"].get("usage"))
        ):
            raw = result.raw_usage or {}
            details = raw.get("prompt_tokens_details") or {}
            if not usage.get("cache_read_tokens") and not (
                type(details.get("cached_tokens")) is int
                and details["cached_tokens"] == 0
            ):
                usage["cache_read_tokens"] = None
            for key, field in (
                ("input_tokens", "prompt_tokens"),
                ("output_tokens", "completion_tokens"),
            ):
                if not usage.get(key) and field not in raw:
                    usage[key] = None


def _paired_complete(reference, regions):
    """A region entered without a paired local return cannot support a comparison.

    Deterministic pre-generation split parents (action='split', no attempts,
    expected pair_digest None) are skipped, provided at least one leaf region
    returned paired local evidence.
    """
    if not regions or len(reference) != len(regions):
        return False
    paired_leaves = 0
    for expected, row in zip(reference, regions, strict=True):
        if (
            row.get("action") == "split"
            and expected[2] is None
            and row.get("attempts") == []
            and not row.get("before")
            and not row.get("prompt_digest")
            and not row.get("pair_digest")
        ):
            continue
        if not (
            row.get("prompt_digest")
            and row.get("pair_digest")
            and row["pair_digest"] == expected[2]
            and row.get("before")
            and row.get("attempts", [])[-1:] == ["returned"]
        ):
            return False
        paired_leaves += 1
    return paired_leaves > 0


def _mining_probe(arm, stats, calls, batch_size):
    turns = [run._call(inv) for inv in calls if inv.get("phase") == "glossary_mining"]
    ids = [t.get("id") for t in turns]
    sent = stats.get("candidates_sent")
    extra = stats.get("extra_sent")
    valid = (
        stats.get("windows") == 1
        and type(sent) is int
        and type(extra) is int
        and 0 <= extra <= sent
        and (arm != "base" or not extra)
        and len(turns) == (sent + batch_size - 1) // batch_size
        and all(ids)
        and len(set(ids)) == len(turns)
        and all(t["backend"] == "agy" and t.get("status") == "completed" for t in turns)
    )
    status = "incomplete"
    if valid:
        status = (
            "control"
            if arm == "base"
            else ("submitted" if extra else "no_extra_candidates")
        )
    return dict(
        status=status,
        exercised=status == "submitted",
        extra_sent=extra,
        candidates_sent=sent,
        call_ids=ids,
        totals=run.summarize_calls(turns),
    )


def _inputs(root, slices, sources, data):
    rows = []
    selected = targets(slices)
    verify_sources([s for s, _ in selected], sources, data)
    for parent, cid in selected:
        source = sources[parent.book]
        prefix = ws._prefix(source, cid, cid)
        spec = replace(parent, start=cid, end=cid)
        snapshot = source / SNAPS / spec.snapshot
        if spec.snapshot == "seed-0003.yaml":
            snapshot = source / SNAPS / "chapter-0003.yaml"
            if not snapshot.exists():
                if not ws._straight(root / "seed.json").is_file():
                    raise ScreenBlocked("verified seed required")
                snapshot = ws._straight(
                    root / run._load(root / "seed.json")["snapshot"]
                )
                if not snapshot.is_relative_to(root) or snapshot.name != spec.snapshot:
                    raise ScreenBlocked("invalid seed index")
        expected = data["evidence"][spec.book]
        raw = prefix[-1]["raw"]["sha256"]
        predecessor = prefix[-2]["translation"]["sha256"]
        if (
            raw != expected["raw"][str(cid)]
            or prefix[parent.predecessor - 1]["translation"]["sha256"]
            != expected["predecessors"][parent.key]
        ):
            raise ScreenBlocked("unexpected screen source")
        rows.append((spec, source, snapshot, raw, predecessor))
    return rows


def execute(args):
    branches = args.branches.split(",")
    if (
        args.group != "kl_dev"
        or args.screen != "5,84,1081"
        or branches != [b for b in ARMS if b in branches]
    ):
        raise ScreenBlocked("unsupported screen")
    root = ws._straight(args.root)
    batch = ws.check_target(
        ws.PROJECT_ROOT / "books", root, root / f"screen-{uuid4().hex}"
    )
    slices, sources, data = read_manifest(root)
    inputs = _inputs(root, slices, sources, data)
    revision = _revision()
    base = run._config(batch, "selected", args.env_file)
    if (
        not base.llama_autostart
        or base.llama_mtp_disabled
        or base.hybrid_chunk_threshold_explicit
        or base.hybrid_chunk_target_explicit
        or base.hybrid_max_local_cjk
        or base.seed_chapters >= 5
        or ("B2d" in branches and base.hybrid_glossary_mode != "agy")
    ):
        raise ScreenBlocked("incompatible screen configuration")
    runtime = run._runtime_fields(base, "selected")
    if runtime["revision"] != revision:
        raise ScreenBlocked("code revision drift")
    batch.mkdir(parents=True)
    try:
        return _execute_batch(batch, branches, inputs, data, base, runtime, revision)
    except Exception as exc:
        run._save(
            batch / "failure.json",
            dict(
                status="blocked",
                error=type(exc).__name__,
                reason=str(exc)
                if isinstance(exc, ScreenBlocked)
                else "screen setup, execution or evidence validation failed",
            ),
        )
        raise


def _execute_batch(batch, branches, inputs, data, base, runtime, revision):
    pins = {}
    contexts = {}
    receipts = []
    for branch in branches:
        mode = "agy" if branch == "B2d" else "off"
        for spec, source, snapshot, raw, prev in inputs:
            reference = []
            for arm in ARMS[branch]:
                print(f"screen={branch} arm={arm} chapter={spec.start}", flush=True)
                clone = _clone(source, batch, spec, snapshot)
                config = base.model_copy(
                    update=dict(
                        workspace_root=clone,
                        run_id=str(uuid4()),
                        hybrid_glossary_mode=mode,
                    )
                )
                actual = {
                    **runtime,
                    "settings": {**runtime["settings"], "hybrid_glossary_mode": mode},
                }
                evidence = run._manifest(
                    spec,
                    "selected",
                    clone,
                    snapshot,
                    config,
                    data["manifest_digest"],
                    actual,
                )
                digest = evidence["input_digest"]
                if (
                    evidence["inputs"]["raw"] != [raw]
                    or evidence["inputs"]["predecessor"] != prev
                    or contexts.setdefault(spec.start, digest) != digest
                ):
                    raise ScreenBlocked("screen input drift")
                evidence.pop("effective_style_digest")
                arm_hash = run._digest(dict(runtime=actual, branch=branch, variant=arm))
                evidence.update(
                    branch=branch,
                    variant=arm,
                    config_digest=arm_hash,
                    experimental=True,
                )
                run._save(clone.parent / "manifest.json", evidence)
                observer = ScreenCollector(clone, spec.book)
                regions = []
                begin = monotonic()
                try:
                    with (
                        run.observe(observer),
                        experiment(branch, arm, reference, regions, pins),
                    ):
                        outcome = run.BookOrchestrator().start(config)
                    measured = any("before" in r for r in regions)
                    probe = None
                    if branch == "B2d":
                        trace_path = (
                            clone
                            / "reports"
                            / "runs"
                            / config.run_id
                            / "run_summary.json"
                        )
                        trace = run._load(trace_path) if trace_path.exists() else {}
                        stats = (trace.get("hybrid_summary") or {}).get(
                            "glossary_windows_mined"
                        ) or {}
                        probe = _mining_probe(
                            arm,
                            stats,
                            trace.get("invocations", []),
                            config.hybrid_glossary_batch_candidates,
                        )
                        if observer.mining != stats:
                            probe.update(status="incomplete", exercised=False)
                    ok = (
                        outcome.status == "completed"
                        and measured
                        and (probe is None or probe["status"] != "incomplete")
                        and (
                            branch not in {"B2a", "B2b"}
                            or _paired_complete(reference, regions)
                        )
                    )
                    path = run._receipt(
                        clone,
                        config,
                        evidence,
                        spec,
                        branch,
                        observer,
                        outcome,
                        monotonic() - begin,
                        name="screen.json",
                        metadata=dict(
                            variant=arm,
                            experimental=True,
                            regions=regions,
                            runtime_pins=pins,
                            config_digest=evidence["config_digest"],
                            mining_probe=probe,
                            role_errors=None,
                            correct_new_names=None,
                            false_accepts=None,
                            quality_review="pending_blind_review",
                            screen_complete=ok,
                        ),
                    )
                    if not ok:
                        raise ScreenBlocked("incomplete probe or mining evidence")

                    receipts.append(
                        dict(
                            mining_status=probe["status"] if probe else None,
                            path=path.relative_to(batch).as_posix(),
                            sha256=run.sha256_file(path),
                            manifest=run.sha256_file(clone.parent / "manifest.json"),
                        )
                    )
                except Exception as exc:
                    run._save(
                        clone.parent / "failure.json",
                        dict(
                            status="blocked",
                            regions=regions,
                            branch=branch,
                            variant=arm,
                            error=type(exc).__name__,
                            reason=str(exc)
                            if isinstance(exc, ScreenBlocked)
                            else "native execution or evidence validation failed",
                        ),
                    )
                    if isinstance(exc, ScreenBlocked):
                        raise
                    raise RuntimeError("screen stopped") from exc
    if _revision() != revision or run._runtime_fields(base, "selected") != runtime:
        raise ScreenBlocked("runtime changed")
    run._save(
        batch / "screen-complete.json",
        dict(
            branches=branches,
            receipts=receipts,
            inputs=contexts,
            runtime_digest=run._digest(runtime),
            review="pending_blind_review",
        ),
    )
    return 0
