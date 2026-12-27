"""Run one isolated benchmark slice. Only private artifacts contain chapter text."""

from collections import Counter, defaultdict
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
import os
import stat
from copy import copy, deepcopy
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from dataclasses import asdict
from hashlib import sha256
from html import unescape
import inspect
import json
from pathlib import Path
import re
import subprocess
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

import yaml

from dich_truyen_agent.orchestrator import hybrid, hybrid_prompt
from dich_truyen_agent.orchestrator.hybrid_budget import budget, prompt_tokens
from dich_truyen_agent.orchestrator.hybrid_prompt import (
    plan_prompt,
    select_glossary,
    render_balanced,
    PromptGlossary,
    _RULES,
)
from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunPolicy
from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
from dich_truyen_agent.qa import run_qa_check
from dich_truyen_agent.orchestrator.tracer import (
    _QUALITY_FIELDS,
    _QUALITY_FLAGS,
    _QUALITY_CODES,
)
from dich_truyen_agent.storage import sha256_file
from tools.hybrid_benchmark import workspace as ws
from tools.hybrid_benchmark.manifest import (
    SliceSpec,
    default_slices,
    manifest_digest,
)


def _digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _save(path, data):
    with ws._straight(path).open("x", encoding="utf8") as stream:
        json.dump(data, stream, indent=2)
    return path


def _load(path):
    return json.loads(ws._straight(path).read_text(encoding="utf8"))


def record_stage(root: Path, book: str, chapter: int, stage: str, text: str) -> Path:
    if chapter < 1 or not all(
        re.fullmatch("[a-z0-9][a-z0-9_-]*", part) for part in (book, stage)
    ):
        raise ValueError("invalid artifact key")
    path = ws._straight(root / "private" / book / str(chapter) / f"{stage}.txt")
    if not path.is_relative_to(ws._straight(ws.PROJECT_ROOT / ".tmp-bench")):
        raise ValueError("private artifact outside benchmark")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8", newline="") as stream:
        stream.write(text)
    return path


def summarize_calls(calls: list[dict]) -> dict:
    """Normalized input_tokens already includes cached tokens."""
    unique = {}
    for call in calls:
        key = call.get("id")
        if not key or unique.setdefault(key, call) != call:
            raise ValueError("missing or conflicting invocation id")
    totals = {}
    for name, backend in (("agy", "agy"), ("local", "llama_server")):
        group = [c for c in unique.values() if c["backend"] == backend]
        totals[name + "_calls"] = len(group)
        for suffix, fields in (
            ("total", ("input_tokens", "output_tokens")),
            ("cached", ("cached_tokens",)),
            ("input", ("input_tokens",)),
            ("output", ("output_tokens",)),
        ):
            values = [c.get(k) for c in group for k in fields]
            totals[name + "_" + suffix] = (
                sum(values)
                if values and all(type(v) is int and v >= 0 for v in values)
                else None
            )
    return totals


def _call(inv):
    out = {
        k: inv[k]
        for k in (
            "id",
            "phase",
            "subphase",
            "chapter_id",
            "attempt",
            "status",
            "model",
            "duration_seconds",
            "source_span",
            "chunk_index",
            "boundary_reason",
            "scene_class",
            "agy_tail",
            "llm_call_count",
            "attempt_id",
            "range",
            "order",
            "slot_context",
            "finish_reason",
            "requested_max_tokens",
            "truncated",
            "effective_style_digest",
            "required_glossary_overflow",
        )
        if k in inv
    }
    usage = inv.get("usage") or {}
    backend = inv.get("backend", "agy")
    cached = usage.get("cache_read_tokens")
    prompt = usage.get("input_tokens")
    # Agy stream exposes uncached input separately. llama reports inclusive input.
    if backend == "agy":
        prompt = (
            prompt + cached if type(prompt) is int and type(cached) is int else None
        )
    if prompt == 0 and usage.get("output_tokens") == 0:
        # Some runners fill absent usage with an all-zero record.
        prompt = cached = None
        usage = {}
    out.update(
        backend=backend,
        input_tokens=prompt,
        cached_tokens=cached,
        output_tokens=usage.get("output_tokens"),
    )
    return out


def _spans(raw, chunks):
    cursor = 0
    spans = []
    for chunk in chunks:
        # The legacy paragraph splitter may collapse blank lines.
        start = None
        for line in chunk.splitlines():
            if not line:
                continue
            pos = raw.index(line, cursor)
            if start is None:
                start = pos
            cursor = pos + len(line)
        spans.append([cursor if start is None else start, cursor])
    return spans


def b2a_pair(after):
    """Offline placement control. Swap only the two delimited data blocks."""
    user = after[1]["content"]
    prefix, body = user.split("<source>\n", 1)
    source, rest = body.split("\n\n<glossary>\n", 1)
    table, suffix = rest.split("</glossary>", 1)
    moved = (
        prefix + "<glossary>\n" + table + "</glossary>\n\n<source>\n" + source + suffix
    )
    return [after[0].copy(), dict(role="user", content=moved)], after


def run_b2a_pair(
    *, runner_for: Callable, book: str, start: int, slot: int, cjk: int, **region
):
    """Offline fixture adapter. Supply independent, identically primed runners.

    Return paired per-region telemetry only. No CLI, workspace, or server startup.
    """
    measured, planned = plan_prompt(slot=slot, cjk=cjk, **region)
    before, after = b2a_pair(measured)
    if not planned.fits or prompt_tokens(before) != planned.prompt:
        raise ValueError("B2a requires a shared fitting budget")
    chars = len(region["raw"])
    rows = []
    for placement, messages in (("before", before), ("after", after)):
        result = runner_for(placement).translate_balanced(
            messages=messages,
            slot_ctx=slot,
            cjk=cjk,
            chars=chars,
            max_tokens=planned.max_tokens,
        )
        prompt = getattr(result, "prompt_tokens", None)
        cached = getattr(result, "cached_tokens", None)
        # The runner fills absent counters with zero. Only trust a zero
        # when the raw backend usage explicitly confirms it.
        raw = getattr(result, "raw_usage", None) or {}
        details = raw.get("prompt_tokens_details")
        reported = details.get("cached_tokens") if isinstance(details, dict) else None
        if type(prompt) is not int or prompt <= 0:
            prompt = None
        if (
            prompt is None
            or type(cached) is not int
            or not 0 <= cached <= prompt
            or (cached == 0 and not (type(reported) is int and reported == 0))
        ):
            cached = None
        rows.append(
            dict(
                book_slug=book,
                chapter_id=region["chapter"],
                source_span=[start, start + chars],
                placement=placement,
                input_tokens=prompt,
                cached_tokens=cached,
                cache_hit_ratio=cached / prompt if cached is not None else None,
            )
        )
    return rows


def b2d_pair(
    *,
    book: str,
    chapter: int,
    texts: list[str],
    known: set[str],
    rejected: set[str],
    proposals: dict[str, str],
    gold: dict[str, str],
    batch_size: int,
):
    """Replay fixed synthetic decisions against both candidate sets, returning counts only."""
    from dich_truyen_agent.orchestrator.hybrid_glossary import (
        extract_window_glossary_candidates,
        rare_name_candidates,
    )

    if batch_size < 1:
        raise ValueError("positive batch size required")
    base = {
        c.term
        for c in extract_window_glossary_candidates(
            texts, existing_terms=known, rejected_terms=rejected
        )
    }
    extra = {
        c.term for c in rare_name_candidates(texts, excluded=base | known | rejected)
    }
    rows = []
    for label, sent in (("control", base), ("B2d", base | extra)):
        accepted = sent & proposals.keys()
        correct = sum(k in gold and gold[k] == proposals[k] for k in accepted)
        rows.append(
            dict(
                book_slug=book,
                chapter_id=chapter,
                variant=label,
                candidates_sent=len(sent),
                batches=(len(sent) + batch_size - 1) // batch_size,
                correct=correct,
                false_accepts=len(accepted) - correct,
            )
        )
    return rows


def b2b_prompts(*, ctx, raw, style, **region):
    """Synthetic paired probes only. Compare names to base, note and craft to names."""
    chunk = ctx.model_copy(
        update={"terms": {k: v for k, v in ctx.terms.items() if k in raw}}
    )
    no_notes = chunk.model_copy(deep=True)
    for term in no_notes.terms.values():
        term.note = None
    # Hold row formatting constant. Control uses all matched entries in glossary order.
    control = []
    for key, term in no_notes.terms.items():
        single = no_notes.model_copy(update={"terms": {key: term}})
        entry = select_glossary(raw, single, cap=10**9)
        control.extend(entry.required + entry.optional)
    base = PromptGlossary(tuple(control), (), False)
    names = select_glossary(raw, no_notes)
    note = select_glossary(raw, chunk)
    rows = {}
    for variant, terms in (
        ("base", base),
        ("names", names),
        ("note", note),
        ("craft", names),
    ):
        messages = render_balanced(raw=raw, style=style, terms=terms, **region)
        if variant != "craft":
            messages[0]["content"] = (
                _RULES + "\n\n" + hybrid._format_style_block(style, shared_craft=False)
            )
        rows[variant] = dict(
            variant=variant,
            messages=messages,
            effective_style_digest=sha256(messages[0]["content"].encode()).hexdigest(),
        )
    return rows


MIN_ECHO_CHARS = 100


def rendered_tail(messages):
    """Extract only unambiguous bounded context from the actual first local prompt."""
    user = messages[1]["content"]
    if user.startswith("### chapter_id:"):
        start, end = (
            "### Ngữ cảnh liền trước (prev_tail)\n",
            "\n\n### Nguyên tác tiếng Trung\n",
        )
        decode = False
    else:
        start, end = "\n<tail>\n", "\n</tail>\n\n<source>\n"
        decode = True
    if user.count(start) != 1 or user.count(end) != 1:
        return None
    tail, found, _ = user.partition(start)[2].partition(end)
    if not found:
        return None
    return unescape(tail) if decode else tail


def tail_suspect(tail: str, text: str) -> bool:
    """Exact long echo requires isolated review, never alter the candidate."""
    return len(tail) >= MIN_ECHO_CHARS and tail in text


def _b1_prompt(state, part, raw, compact):
    """Keep archived Task 12 prompt and budgeting independent of B2 changes."""
    messages = hybrid.LlamaServerRunner.translation_messages(
        chapter_id=state.cid,
        style_data=state.style,
        glossary_context_text=compact,
        system_glossary_context_text=hybrid._format_local_glossary_compact(state.ctx),
        prev_tail_text=state.tail,
        raw_text=raw,
        is_continuation=part.continuation,
    )
    return messages, budget(
        state.slot, prompt_tokens(messages), part.cjk_count, len(raw)
    )


def _balanced_text(parts, cid):
    joined = hybrid.normalize_cjk_punctuation("\n\n".join(parts))
    return hybrid.canonical_chapter_text(
        hybrid.normalize_staged_chapter_header(joined, cid), cid
    )


def _balanced_binding(config, state, attempt_id):
    return dict(
        run_id=config.run_id,
        chapter_id=state.cid,
        attempt_id=attempt_id,
        policy_digest=_digest(RunPolicy.from_config(config).model_dump(mode="json")),
        source_digest=sha256(state.raw.encode()).hexdigest(),
        glossary_digest=sha256(state.ctx.model_dump_json().encode()).hexdigest(),
        style_digest=_digest(state.style),
        tail_digest=_digest(state.tail),
        slot=state.slot,
    )


class StageCollector:
    def __init__(self, root, book):
        self.root = root
        self.book = book
        self.artifacts = defaultdict(dict)
        self.previous_reviews = {}
        self.tails = {}
        self.whole_agy = set()
        self.pending = {}
        self.attempts = defaultdict(int)
        self.replay_calls = []
        self.replaying = False
        self.replayed = set()
        self.selected_inputs = {}
        self.selected_proofs = {}
        self.meta = {}

    def tail_review(self, cid):
        # Only a local artifact provides evidence of a covered generation path.
        if cid in self.previous_reviews:
            return self.previous_reviews[cid]
        result = dict(local=None, final=None)
        tail = self.tails.get(cid)
        artifacts = self.artifacts[cid]
        if not tail or len(tail) < MIN_ECHO_CHARS or "local" not in artifacts:
            return result
        for key in result:
            if key == "final" and (cid in self.whole_agy or cid in self.replayed):
                continue
            if key in artifacts:
                result[key] = tail_suspect(
                    tail, (self.root / artifacts[key]).read_text(encoding="utf8")
                )
        return result

    def save(self, cid, stage, text):
        path = record_stage(
            self.root, self.book, cid, f"attempt-{self.attempts[cid]}-{stage}", text
        )
        return path.relative_to(self.root).as_posix()

    def __call__(self, event, pipe, **data):
        if event == "chapter":
            cid = self.cid = data["chapter"]
            self.attempts[cid] += 1
            self.artifacts[cid] = {}
            self.selected_inputs.pop(cid, None)
            self.tails.pop(cid, None)
            self.whole_agy.discard(cid)
            self.spans = (
                []
                if getattr(pipe, "balanced", False)
                else _spans(data["raw"], data["chunks"])
            )
            self.before = []
            self.after = []
            self.inputs = data
            self.meta = {}
        elif event == "balanced_inputs":
            state = data["state"]
            if (
                state.cid != self.cid
                or state.accepted
                or state.texts
                or state.escalated
            ):
                raise ValueError("invalid initial balanced state")
            self.selected_inputs[self.cid] = (
                deepcopy(pipe.config),
                deepcopy(state),
                pipe._attempt_id,
            )
        elif event == "whole_agy":
            self.whole_agy.add(data["chapter"])
        elif event == "local_tail":
            self.tails[self.cid] = data["tail"]
        elif event == "rendered_tail":
            self.tails[self.cid] = rendered_tail(data["messages"])
        elif event == "balanced_chapter":
            if data["chapter"] != self.cid:
                raise ValueError("unexpected balanced chapter")
            if data["source_clean"] is True:
                if self.cid in self.selected_inputs:
                    binding = _balanced_binding(*self.selected_inputs.pop(self.cid))
                    self._balanced_stages(pipe, data["text"], binding)
                    return
                self.artifacts[self.cid]["local"] = self.save(
                    self.cid, "local", data["text"]
                )
                if pipe is not None:
                    local = self.root / self.artifacts[self.cid]["local"]
                    _save(
                        local.with_suffix(".json"),
                        dict(
                            run_id=pipe.config.run_id,
                            chapter_id=self.cid,
                            attempt_id=pipe._attempt_id,
                            artifact=local.relative_to(self.root.parent).as_posix(),
                            sha256=sha256_file(local),
                        ),
                    )
        elif event == "chunk":
            self.idx = data["index"]
            self.meta = dict(
                chunk_index=self.idx,
                source_span=self.spans[self.idx],
                agy_tail=data["agy_tail"],
            )
        elif event == "crash":
            pipe.tracer.record_invocation(
                dict(
                    phase="chapter_translation",
                    backend="llama_server",
                    status="crashed",
                    chapter_id=self.cid,
                    **self.meta,
                )
            )
        elif event == "call":
            if getattr(pipe, "balanced", False):
                return  # Native balanced telemetry is already complete.
            inv = data["inv"]
            if inv.get("backend") == "llama_server" and inv.get("usage"):
                raw = getattr(data.get("res"), "raw_usage", {}) or {}
                usage = inv["usage"]
                if not usage["cache_read_tokens"] and "cached_tokens" not in (
                    raw.get("prompt_tokens_details") or {}
                ):
                    usage["cache_read_tokens"] = None
                if not usage["input_tokens"] and "prompt_tokens" not in raw:
                    usage["input_tokens"] = None
                if not usage["output_tokens"] and "completion_tokens" not in raw:
                    usage["output_tokens"] = None
            if inv.get("chapter_id") == getattr(self, "cid", None) and (
                inv["phase"] == "chunk_escalation"
                or inv.get("subphase")
                in ("chunk", "translate", "local_repair", "post_agy_repair")
            ):
                inv.update(self.meta)
        elif event in ("normalized", "processed"):
            self.save(self.cid, f"chunk-{self.idx}-{event}", data["text"])
            if event == "normalized":
                self.before.append(data["text"])
            elif (
                not data["accepted"]
                and not self.replaying
                and self.cid not in self.pending
            ):
                # Freeze before any agy rescue can update the glossary or tail.
                contexts = [
                    hybrid.build_chapter_glossary_context(
                        pipe.workspace_root, self.cid, c
                    )
                    for c in self.inputs["chunks"]
                ]
                self.pending[self.cid] = (pipe, self.inputs, contexts)
        elif event == "accepted":
            self.after.append(data["text"])
            if len(self.after) == len(self.spans):
                for key, parts in (("normalized", self.before), ("local", self.after)):
                    joined = hybrid.normalize_cjk_punctuation(
                        "\n\n".join(s.strip() for s in parts)
                    )
                    joined = hybrid.normalize_staged_chapter_header(joined, self.cid)
                    self.artifacts[self.cid][key] = self.save(self.cid, key, joined)
                self.pending.pop(self.cid, None)

    def _balanced_stages(self, pipe, text, binding):
        state = pipe._state
        cid = state.cid
        if (
            not state.complete
            or state.escalated
            or not state.accepted
            or len(state.normalized) != len(state.accepted)
            or _balanced_text(state.texts, cid) != text
        ):
            raise ValueError("incomplete balanced stages")
        stages = self.artifacts[cid]
        stages["normalized"] = self.save(
            cid, "normalized", _balanced_text(state.normalized, cid)
        )
        stages["local"] = self.save(cid, "local", text)
        local = self.root / stages["local"]
        proof = dict(
            binding,
            artifact=local.relative_to(self.root.parent).as_posix(),
            sha256=sha256_file(local),
            normalized_sha256=sha256_file(self.root / stages["normalized"]),
            stage_attempt_id=pipe._attempt_id,
            ranges=[[part.start, part.end] for part in state.accepted],
        )
        _save(local.with_suffix(".json"), proof)

    def replay_selected(self, cid, native_calls):
        """Replay only a frozen, pre-escalation balanced chapter after native timing."""
        if cid not in self.selected_inputs:
            return
        config, state, attempt = self.selected_inputs.pop(cid)
        if (
            not attempt
            or not any(
                i.get("chapter_id") == cid and i.get("attempt_id") == attempt
                for i in native_calls
            )
            or not any(
                i.get("chapter_id") == cid
                and i["backend"] == "agy"
                and i["phase"] in {"chapter_translation", "chunk_escalation"}
                for i in native_calls
            )
            or (cid > 1 and not state.tail.strip())
            or not state.raw.strip()
            or state.ctx.chapter_id != cid
        ):
            return
        binding = _balanced_binding(config, state, attempt)
        calls = []
        decisions = []
        tracer = SimpleNamespace(
            summary=SimpleNamespace(hybrid_summary=None),
            record_invocation=lambda inv: calls.append(_call(inv)),
            record_quality=decisions.append,
        )
        self.cid = cid
        self.tails.pop(cid, None)
        started = monotonic()
        with TemporaryDirectory() as temp:
            pipe = hybrid.HybridTranslationPipeline(
                config=config,
                workspace_root=Path(temp) / "replay",
                run_dir=Path(temp),
                tracer=tracer,
                journal=None,
                observer=self,
            )
            pipe._attempt_id = str(uuid4())
            pipe._state = state
            try:
                if pipe._ensure_llama_started() or pipe._slot_context() != state.slot:
                    return
                self.attempts[cid] += 1
                self.replayed.add(cid)
                stop = pipe._balanced_ranges(state, [state.raw], local_only=True)
                if not stop and state.complete:
                    text = _balanced_text(state.texts, cid)
                    pipe._prepare_quality_record(cid, state.raw, text)
                    self._balanced_stages(pipe, text, binding)
            except (hybrid._Collision, hybrid._Rejected):
                pass
            finally:
                pipe.llama_manager.stop()
                if cid in self.replayed:
                    self.replay_calls.extend(calls)
                    self.selected_proofs[cid] = dict(
                        binding,
                        stage_attempt_id=pipe._attempt_id,
                        seconds=monotonic() - started,
                        calls_digest=_digest(calls),
                        decisions=decisions,
                    )

    def record_invocation(self, inv):
        self.replay_calls.append(_call(dict(inv, id=str(uuid4()))))

    def replay(self):
        """A separate local-only pass after operational timing. No staging, agy or promotion."""
        self.replaying = True
        for cid, (original, inputs, contexts) in list(self.pending.items()):
            pipe = copy(original)
            pipe.hs = hybrid._ensure_hybrid_summary(
                original.tracer.summary.model_copy(deep=True), "hybrid"
            )
            pipe.tracer = self
            pipe._wall_samples = []
            pipe._decode_samples = []
            pipe._llama_started = False
            pipe._consecutive_crashes = 0
            self("chapter", pipe, **inputs)
            tail = inputs["tail"]
            style = inputs["style"]
            try:
                if pipe._ensure_llama_started():
                    continue
                self.replayed.add(cid)
                for idx, (raw, ctx) in enumerate(
                    zip(inputs["chunks"], contexts, strict=True)
                ):
                    self("chunk", pipe, index=idx, agy_tail=False)
                    text, ver, _, stop = pipe._local_chunk(
                        cid,
                        raw,
                        ctx,
                        hybrid._format_local_glossary_compact(ctx),
                        inputs["glossary"],
                        tail,
                        idx > 0,
                        inputs["chunked"],
                        style,
                        str(style.get("tone") or ""),
                    )
                    if stop or ver is None:
                        break
                    text, _ = hybrid.replace_residual_multiword_rejected_aliases(
                        text, ctx
                    )
                    self("accepted", pipe, text=text)
                    tail = text[-hybrid.LOCAL_CHUNK_PREV_TAIL_CHARS :]
            finally:
                pipe.llama_manager.stop()


@contextmanager
def observe(observer, *, b1=False):
    original = hybrid.HybridTranslationPipeline.__init__

    def create(self, **kwargs):
        if kwargs["workspace_root"] == observer.root:
            kwargs["observer"] = observer
        original(self, **kwargs)
        if b1 and kwargs.get("observer") is observer:
            self._benchmark_prompt = _b1_prompt

    with patch.object(hybrid.HybridTranslationPipeline, "__init__", create):
        yield


def _config(clone, branch, env_file):
    cls = OrchestratorConfig
    if env_file is None:
        env_file = ws.PROJECT_ROOT / ".env"
    global_model, translation = cls.resolve_models(env_file=env_file)
    fallback, explicit = cls.resolve_fallback_model(env_file=env_file)
    floor, weekly, wait = cls.resolve_quota_settings(env_file=env_file)
    settings = cls.resolve_hybrid_settings(
        explicit_engine="agy" if branch == "A" else "hybrid",
        explicit_quality_profile="balanced"
        if branch in {"B1", "selected"}
        else "legacy",
        env_file=env_file,
    )
    if branch != "A":
        from dich_truyen_agent.orchestrator.runners.llama_server import (
            validate_loopback_url,
        )

        validate_loopback_url(settings["llama_url"])
    return cls(
        seed_chapters=cls.resolve_seed_chapters(env_file=env_file),
        workspace_root=clone,
        start_at="translate",
        stop_after="translate",
        global_model=global_model,
        translation_model=translation,
        escalation_model=cls.resolve_escalation_model(env_file=env_file),
        fallback_model=fallback,
        fallback_model_explicit=explicit,
        batch_size=cls.resolve_batch_size(env_file=env_file),
        quota_floor_5h=floor,
        quota_floor_weekly=weekly,
        quota_auto_wait_5h=wait,
        **settings,
    )


def _start(config):
    outcome = BookOrchestrator().start(config)
    if outcome.status != "completed":
        raise RuntimeError(
            f"benchmark {outcome.run_id}: {outcome.status} ({outcome.error_code})"
        )


def _snapshot(source, output, spec, native):
    directory = source / "checkpoints" / "glossary-snapshots"
    if spec.snapshot != "seed-0003.yaml":
        return directory / spec.snapshot
    index = ws._straight(output / "seed.json")
    if index.exists():
        path = ws._straight(output / _load(index)["snapshot"])
        if not path.is_relative_to(output.absolute()) or path.name != spec.snapshot:
            raise ValueError("invalid seed index")
        return path
    historical = directory / "chapter-0003.yaml"
    if historical.exists():
        return historical
    output.mkdir(parents=True, exist_ok=True)
    # Exclusive reservation prevents simultaneous branches from generating different seeds.
    lock = ws._straight(output / "seed.lock")
    with lock.open("x"):
        pass
    try:
        if index.exists():
            return _snapshot(source, output, spec, native)
        path = ws.bootstrap_seed(source, output, native)
        _save(index, {"snapshot": path.relative_to(output.absolute()).as_posix()})
        return path
    finally:
        lock.unlink()


def _guard(spec, branch, source, output, frozen_digest, manifest):
    if branch not in {"L0", "A", "B1", "selected"} or (
        branch == "B1" and spec.group != "kl_dev"
    ):
        raise ValueError("benchmark variant is not implemented")
    digest = manifest_digest(manifest)
    if (
        spec not in manifest
        or tuple(row for row in manifest if row.group == "kl_dev")
        != default_slices()[:3]
    ):
        raise ValueError("slice outside approved development manifest")
    ws.check_target(source, output, output / f"event-{uuid4()}.json")
    if (spec.group == "kl_dev") != (frozen_digest is None):
        raise ValueError("incorrect freeze scope")
    return digest


_runtime_env = ContextVar("benchmark_runtime_env", default=None)


@contextmanager
def runtime_environment(env_file):
    token = _runtime_env.set(env_file)
    try:
        yield
    finally:
        _runtime_env.reset(token)


def configured_runtime():
    return _config(ws.PROJECT_ROOT, "L0", _runtime_env.get())


def local_runtime_file(value):
    """Check configured paths from the volume root down, before following any links."""
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or path.as_posix().startswith("//"):
        raise ValueError("expected absolute local runtime file")
    if os.name == "nt":
        import ctypes

        if (
            not re.fullmatch("[A-Za-z]:", path.drive)
            or any(":" in part for part in path.parts[1:])
            or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6)
        ):
            raise ValueError("expected local volume")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("redirected runtime file")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("expected regular runtime file")
    return path


def _runtime_fields(config, branch):
    settings = config.model_dump(
        mode="json", exclude={"workspace_root", "run_id", "llama_url"}
    )
    files = {}
    for key in ("llama_bin", "llama_model", "llama_mtp_model", "llama_lora"):
        value = settings.pop(key)
        files[key] = (
            sha256_file(local_runtime_file(value))
            if value and branch in {"L0", "B1", "selected"}
            else None
        )
    if branch in {"L0", "B1", "selected"} and not all(
        files[k] for k in ("llama_bin", "llama_model", "llama_mtp_model")
    ):
        raise ValueError("hybrid requires explicit server, model and MTP paths")
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, text=True
    ).strip()
    return dict(
        endpoint_digest=_digest(config.llama_url),
        settings=settings,
        file_hashes=files,
        revision=revision,
        template=sha256_file(Path(inspect.getfile(hybrid.LlamaServerRunner))),
        sampling=None
        if branch == "A"
        else dict(temperature=0.2, top_p=0.95, top_k=64, min_p=0.05),
        prompt_digest=sha256_file(Path(hybrid_prompt.__file__))
        if branch == "selected"
        else None,
    )


def _manifest(spec, branch, clone, snapshot, config, digest, runtime=None):
    rows = ws._prefix(clone, spec.end, spec.start)
    inputs = {
        "snapshot": sha256_file(snapshot),
        "style": sha256_file(clone / "style.yaml"),
        "glossary": sha256_file(clone / "glossary.yaml"),
        "stop_list": sha256_file(clone / ws.STOP_LIST)
        if (clone / ws.STOP_LIST).is_file()
        else None,
        "predecessor": rows[spec.predecessor - 1]["translation"]["sha256"],
        "raw": [row["raw"]["sha256"] for row in rows[spec.start - 1 :]],
    }
    runtime = runtime or _runtime_fields(config, branch)
    style = yaml.safe_load((clone / "style.yaml").read_text(encoding="utf8"))
    if not isinstance(style, dict):
        style = {"name": "general", "tone": ""}
    effective = (
        hybrid._format_style_block(style)
        if branch in {"L0", "B1", "selected"}
        else None
    )
    return dict(
        variant=branch,
        **runtime,
        effective_style_digest=sha256(effective.encode()).hexdigest()
        if effective
        else inputs["style"],
        comparison="operational_fresh_mining" if branch == "B1" else None,
        slice=asdict(spec),
        branch=branch,
        run_id=config.run_id,
        manifest_digest=digest,
        inputs=inputs,
        input_digest=_digest(inputs),
        seed=None,
        reconstructed_seed=snapshot.name == "seed-0003.yaml",
    )


def _decisions(directory, spec):
    counts = defaultdict(Counter)
    path = ws._straight(directory / "hybrid-quality.jsonl")
    if path.exists():
        with path.open(encoding="utf8") as stream:
            for line in stream:
                event = json.loads(line)
                cid = event.get("chapter_id")
                if cid not in range(spec.start, spec.end + 1):
                    continue
                if (
                    event["run_id"] != directory.name
                    or event["revision"] != "balanced-v1"
                ):
                    raise ValueError("unexpected quality event")
                row = counts[cid]
                row["events"] += 1
                for key in _QUALITY_FLAGS:
                    row[key] += int(event.get(key) is True)
                for key, allowed in _QUALITY_FIELDS.items():
                    if event.get(key) in allowed:
                        row[f"{key}.{event[key]}"] += 1
                for key in ("codes_before", "codes_after"):
                    for code in event.get(key, []):
                        if code in _QUALITY_CODES:
                            row[f"{key}.{code}"] += 1
    return counts


def _qa_counts(clone, spec):
    counts = defaultdict(Counter)
    for finding in run_qa_check(clone).findings:
        if spec.start <= finding.chapter_id <= spec.end:
            row = counts[finding.chapter_id]
            row[finding.severity] += 1
            row[f"{finding.severity}.{finding.finding_type.value}"] += 1
    return counts


def run_slice(
    spec: SliceSpec,
    branch: str,
    workspace: Path,
    output: Path,
    *,
    frozen_digest: str | None = None,
    manifest: tuple[SliceSpec, ...] | None = None,
    env_file: Path | None = None,
    run_native: Callable[[Path], None] | None = None,
) -> Path:
    """Use a shared private output root and a read-only source book directory."""
    output = output.absolute()
    digest = _guard(
        spec,
        branch,
        workspace,
        output,
        frozen_digest,
        default_slices() if manifest is None else manifest,
    )
    native = run_native or (lambda target: _start(_config(target, "A", env_file)))
    from tools.hybrid_benchmark import evidence as ev, lifecycle

    if branch in {"selected", "L0"} or spec.group != "kl_dev":
        with runtime_environment(env_file):
            return lifecycle.execute(
                output,
                spec,
                branch,
                workspace,
                default_slices() if manifest is None else manifest,
                digest,
                frozen_digest,
                env_file,
                native,
            )
    if branch == "B1" and ev._revision() != ev.B1:
        raise ValueError("B1 requires the archived cd38da9 checkout")
    snapshot = _snapshot(workspace, output, spec, native)
    clone = ws.prepare_slice(workspace, output, spec, snapshot)
    config = _config(clone, branch, env_file)
    evidence = _manifest(spec, branch, clone, snapshot, config, digest)
    _save(clone.parent / "manifest.json", evidence)
    observer = StageCollector(clone, spec.book)
    begin = monotonic()

    try:
        with observe(observer, b1=branch == "B1"):
            outcome = BookOrchestrator().start(config)
        elapsed = monotonic() - begin
        return _receipt(
            clone, config, evidence, spec, branch, observer, outcome, elapsed
        )
    except Exception as exc:
        _save(
            clone.parent / "failure.json",
            dict(
                run_id=config.run_id,
                branch=branch,
                slice_key=spec.key,
                status="error",
                error=type(exc).__name__,
                input_digest=evidence["input_digest"],
            ),
        )
        raise RuntimeError("benchmark failed") from exc


def wait_seconds(trace):
    events = trace.get("quota_wait_events")
    wait = None
    if isinstance(events, list):
        waits = [
            event.get("actual_seconds", event.get("wait_seconds")) for event in events
        ]
        if all(type(t) in (float, int) and t >= 0 for t in waits):
            wait = sum(waits)
    return wait


def _receipt(
    clone,
    config,
    evidence,
    spec,
    branch,
    observer,
    outcome,
    elapsed,
    *,
    name="summary.json",
    metadata=None,
):
    directory = clone / "reports" / "runs" / config.run_id
    path = ws._straight(directory / "run_summary.json")
    completed = outcome.status == "completed"
    trace = _load(path) if completed or path.exists() else {}
    calls = [_call(inv) for inv in trace.get("invocations", [])]
    measured = set(range(spec.start, spec.end + 1))
    # Local glossary mining and repairs share the chapter_translation phase.
    translated = {
        call["chapter_id"]
        for call in calls
        if call.get("chapter_id") in measured
        and (
            call.get("phase") == "chunk_escalation"
            or (
                call.get("phase") == "chapter_translation"
                and call.get("subphase") in (None, "translate", "chunk")
            )
        )
    }
    if completed and translated != measured:
        raise ValueError("missing chapter translation evidence")
    decisions = (
        _decisions(directory, spec)
        if branch in {"B1", "selected"} or branch.startswith("B2")
        else {}
    )
    mining = (trace.get("hybrid_summary") or {}).get("glossary_windows_mined") or {}
    code = getattr(outcome, "error_code", None)
    if code and not re.fullmatch("[a-z0-9_]{1,80}", code):
        code = "unknown"
    wait = wait_seconds(trace)
    records = ws._prefix(clone, spec.end, spec.start)
    catalog = ws._rows(clone, "chapters.yaml", spec.end)
    qa = _qa_counts(clone, spec)
    stopped = False
    replay_start = monotonic()
    replay_time = 0
    if branch == "L0" and completed:
        observer.replay()
        replay_time = monotonic() - replay_start
    rows = []
    for rec in records[spec.start - 1 :]:
        cid = rec["chapter_id"]

        artifacts = observer.artifacts[cid]
        promoted = rec["translation"]["status"] == "completed"
        if promoted:
            if branch == "selected":
                observer.replay_selected(cid, calls)
            if stopped:
                raise ValueError("translation gap")
            path = ws._record(
                clone,
                rec["translation"],
                "translations",
                catalog[cid - 1]["translation_filename"],
            )
            if "final" not in artifacts:
                artifacts["final"] = observer.save(
                    cid, "final", path.read_text(encoding="utf8")
                )
            elif ws._straight(clone / artifacts["final"]).read_text(
                encoding="utf8"
            ) != path.read_text(encoding="utf8"):
                raise ValueError("prior promotion changed")
            chapter_status = "completed"
        else:
            if completed:
                raise ValueError("incomplete translation")
            chapter_status = "not_run" if stopped else outcome.status
            stopped = True
        raw = (clone / rec["raw"]["canonical_path"]).read_text(encoding="utf8")
        if branch in {"A", "L0"}:
            for call in calls:
                if (
                    call.get("chapter_id") == cid
                    and call.get("phase") == "chapter_translation"
                ):
                    call.setdefault("source_span", [0, len(raw)])
        status = (
            "complete"
            if "local" in artifacts
            else ("local_failed" if cid in observer.replayed else "not_measured")
        )
        rows.append(
            dict(
                book_slug=spec.book,
                chapter_id=cid,
                branch=branch,
                status=chapter_status,
                quality=decisions.get(cid),
                qa=qa[cid] if promoted else None,
                raw_cjk=hybrid.count_cjk_chars(raw),
                local_status=status,
                local_score=None,
                tail_echo_review=observer.tail_review(cid),
                local_replayed=cid in observer.replayed,
                **(
                    {"replay_proof": observer.selected_proofs[cid]}
                    if cid in observer.selected_proofs
                    else {}
                ),
                artifacts={
                    key: f"{clone.name}/{path}" for key, path in artifacts.items()
                },
            )
        )
    return _save(
        clone.parent / name,
        dict(
            **(metadata or {}),
            run_id=config.run_id,
            manifest_digest=evidence["manifest_digest"],
            status=outcome.status,
            error_code=code,
            mining={
                k: mining[k]
                for k in (
                    "windows",
                    "candidates_sent",
                    "terms_accepted",
                    "candidates_rejected",
                    "extra_batches",
                    "extra_sent",
                    "extra_accepted",
                    "extra_rejected",
                    "warnings",
                )
                if type(mining.get(k)) is int
            },
            trace_available=bool(translated),
            input_digest=evidence["input_digest"],
            group=spec.group,
            slice_key=spec.key,
            book_slug=spec.book,
            branch=branch,
            rows=rows,
            calls=calls,
            totals=summarize_calls(calls) if calls else None,
            wall_seconds=elapsed,
            wait_seconds=wait,
            replay_calls=observer.replay_calls,
            replay_seconds=sum(
                (p["seconds"] for p in observer.selected_proofs.values()), 0
            )
            if branch == "selected"
            else replay_time,
        ),
    )


def run_b2c(*, book, raw, ctx, tone, role_errors: Callable):
    """Offline paired diagnostic. The caller supplies reviewed source offsets per variant."""
    state = hybrid.BalancedChapter(ctx.chapter_id, raw, ctx, {"tone": tone})
    legacy = (
        hybrid.split_chapter_into_semantic_chunks(raw, target_cjk=4000)
        if hybrid.count_cjk_chars(raw) > 6500
        else [raw]
    )
    variants = {"legacy": hybrid._initial_ranges(state, legacy)}
    for label, overrides in (
        ("fixed", dict(hybrid_chunk_threshold_cjk=2000, hybrid_chunk_target_cjk=2000)),
        ("adaptive", {}),
    ):
        cfg = OrchestratorConfig(
            workspace_root=Path("."),
            engine="hybrid",
            hybrid_quality_profile="balanced",
            **overrides,
        )
        variants[label] = hybrid.plan_chapter(raw, ctx, cfg, tone=tone)
    # Use one source mask even when a divider is internal in one arm
    # and separates two spans in another.
    prose = {i for i, char in enumerate(raw) if char.isalnum()}
    for plans in variants.values():
        for part in plans:
            for marker in (*part.markers, part.boundary_after):
                if marker is not None:
                    prose.difference_update(range(marker.start, marker.end))
    rows = []
    for variant, plans in variants.items():
        errors = list(role_errors(variant, tuple(plans)))
        if any(type(i) is not int or i not in prose for i in errors):
            raise ValueError("role error outside source prose")
        rows.append(
            dict(
                book_slug=book,
                chapter_id=ctx.chapter_id,
                variant=variant,
                source_span=[0, len(raw)],
                chunk_count=len(plans),
                role_errors=errors,
                chunks=[
                    dict(
                        source_span=[part.start, part.end],
                        reason=part.reason,
                        boundary_after=asdict(part.boundary_after)
                        if part.boundary_after
                        else None,
                        role_errors=[i for i in errors if part.start <= i < part.end],
                    )
                    for part in plans
                ],
            )
        )
        if sum(len(chunk["role_errors"]) for chunk in rows[-1]["chunks"]) != len(
            errors
        ):
            raise ValueError("role error coverage mismatch")
    return rows
