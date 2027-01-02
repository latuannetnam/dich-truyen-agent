"""Isolated benchmark driver, immutable receipts, and segment/A usage adapters (v2133)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import threading
from typing import Any, Literal

from .golden import fingerprint

_REQUIRED_USAGE = ("input_tokens", "output_tokens", "cache_read_tokens", "total_tokens")
_THINKING = "thinking_tokens"
_PHASE_ORDER = ("offline", "dev", "freeze", "independent", "e2e", "report")
_CATEGORIES = ("production", "grading", "shadow", "quota_probe")


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


def _checked_usage(value: Any) -> dict[str, int] | None:
    if not isinstance(value, Mapping):
        return None
    out: dict[str, int] = {}
    for key in _REQUIRED_USAGE:
        val = _count(value.get(key))
        if val is None:
            return None
        out[key] = val
    if out["input_tokens"] + out["output_tokens"] != out["total_tokens"]:
        return None
    if _THINKING in value and value[_THINKING] is not None:
        thinking = _count(value[_THINKING])
        if thinking is None or thinking > out["output_tokens"]:
            return None
        out[_THINKING] = thinking
    return out


def seal(path: Path, data: Any) -> str:
    """Write canonical JSON exclusively, fsync it, and return its fingerprint."""
    path = Path(path)
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as fh:
        fh.write(encoded)
        fh.flush()
        os.fsync(fh.fileno())
    return fingerprint(data)


def verify(path: Path, expected: str) -> Any:
    """Load JSON and verify it matches the expected canonical fingerprint."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("receipt mismatch") from exc
    if fingerprint(data) != expected:
        raise ValueError("receipt mismatch")
    return data


def seal_phase_receipt(
    path: Path,
    *,
    phase: str,
    candidate_sha: str,
    payload: Mapping[str, Any],
    parent_path: Path | None = None,
    parent_sha256: str | None = None,
) -> str:
    """Seal an immutable phase receipt chained to its parent receipt digest."""
    if phase not in _PHASE_ORDER:
        raise ValueError(f"unknown phase: {phase!r}")
    if phase != "offline":
        if parent_path is None or not parent_sha256:
            raise ValueError("non-offline phase requires a verified parent receipt")
        parent = verify(parent_path, parent_sha256)
        if parent.get("candidate_sha") != candidate_sha:
            raise ValueError("candidate SHA mismatch across phase chain")
        if _PHASE_ORDER.index(parent["phase"]) >= _PHASE_ORDER.index(phase):
            raise ValueError("invalid phase receipt ordering")
    record = {
        "phase": phase,
        "candidate_sha": candidate_sha,
        "parent_sha256": parent_sha256,
        "payload": dict(payload),
    }
    return seal(path, record)


def verify_phase_receipt(
    path: Path,
    *,
    expected_sha256: str,
    expected_phase: str,
    expected_candidate_sha: str,
    expected_parent_sha256: str | None = None,
) -> dict[str, Any]:
    """Verify a phase receipt's digest, phase, candidate SHA, and parent link."""
    data = verify(path, expected_sha256)
    if (
        not isinstance(data, dict)
        or data.get("phase") != expected_phase
        or data.get("candidate_sha") != expected_candidate_sha
        or data.get("parent_sha256") != expected_parent_sha256
    ):
        raise ValueError("phase receipt chain mismatch")
    return data


def verify_slice_workspace(
    workspace_root: Path,
    benchmark_root: Path,
    registrations: Mapping[Path, Any],
    *,
    resume: bool = False,
    claimed: Any = None,
    translated_lookahead_ids: Sequence[int] = (),
) -> dict[str, Any]:
    """Verify physical registration and scope receipt hashes before touching metadata."""
    from .access import physical
    from .policy import Manifest, bind_registered

    checked_root = physical(benchmark_root, workspace_root)
    arm = bind_registered(
        checked_root,
        benchmark_root,
        registrations,
        resume=resume,
        claimed=claimed,
    )
    rel = checked_root.relative_to(benchmark_root.absolute())
    frozen = registrations[rel]
    bound_digest: str | None = None
    if arm is not None and frozen is not None:
        manifest_obj = Manifest.model_validate(frozen)
        scope_hash = fingerprint(manifest_obj.model_dump(mode="json"))
        bound_digest = fingerprint([arm.model_dump(mode="json"), scope_hash])

    receipt_path = checked_root / "reports" / "benchmark-scope.json"
    if not receipt_path.is_file():
        raise ValueError("missing benchmark-scope.json receipt")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if not isinstance(receipt, dict):
        raise ValueError("invalid benchmark-scope.json receipt")

    copied_hashes = receipt.get("copied_hashes")
    if not isinstance(copied_hashes, dict) or not copied_hashes:
        raise ValueError("missing copied_hashes in benchmark-scope.json")
    for rel_file, expected_hex in copied_hashes.items():
        file_path = physical(checked_root, checked_root / str(rel_file))
        if sha256(file_path.read_bytes()).hexdigest() != expected_hex:
            raise ValueError(f"copied artifact hash mismatch: {rel_file}")

    start = int(receipt["start"])
    end = int(receipt["end"])
    predecessor = int(receipt["predecessor"])
    lookahead = [int(x) for x in receipt.get("lookahead", ())]
    for cid in translated_lookahead_ids:
        if int(cid) not in lookahead:
            raise ValueError(f"lookahead chapter {cid} outside authorized scope")
    graded_ids = list(range(start, end + 1))
    scheduled_ids = sorted(set(graded_ids) | {int(x) for x in translated_lookahead_ids})
    if predecessor in scheduled_ids:
        raise ValueError("setup-only predecessor cannot be scheduled for translation")

    return {
        "workspace_root": checked_root,
        "arm": arm,
        "bound_digest": bound_digest,
        "predecessor": predecessor,
        "graded_chapter_ids": graded_ids,
        "scheduled_chapter_ids": scheduled_ids,
        "lookahead_chapter_ids": lookahead,
        "receipt": receipt,
    }


@dataclass(frozen=True)
class ExperimentBinding:
    """Immutable benchmark experiment binding attached to verified candidate runners."""

    experiment_digest: str
    chapter_ids: frozenset[int] = frozenset()


def prepare_bound_b(
    *,
    verified_binding: Mapping[str, Any],
    runner: Any,
    run_dir: Path,
    lock_checker: Callable[[], bool],
    stage_mode: Literal["shadow", "recover"] = "shadow",
    worker_cwd: Path | None = None,
) -> tuple[Any, Callable[..., Any]]:
    """Attach ExperimentBinding ONLY after binding is verified; never call for arm A."""
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline

    from .stage import StagingRecoveryHook

    arm = verified_binding.get("arm")
    bound_digest = verified_binding.get("bound_digest")
    scheduled = verified_binding.get("scheduled_chapter_ids")
    ws_root = verified_binding.get("workspace_root")
    if arm is None or not bound_digest or not scheduled or ws_root is None:
        raise ValueError("prepare_bound_b requires a verified B binding")

    runner.reader_experiment = ExperimentBinding(
        experiment_digest=str(bound_digest),
        chapter_ids=frozenset(int(cid) for cid in scheduled),
    )
    hook = StagingRecoveryHook(
        workspace_root=ws_root,
        run_dir=run_dir,
        lock_checker=lock_checker,
        mode=stage_mode,
        worker_cwd=worker_cwd,
    )

    def _factory(**kwargs: Any) -> HybridTranslationPipeline:
        kwargs.setdefault("stage_hook", hook)
        return HybridTranslationPipeline(**kwargs)

    return runner, _factory


def run_bound(
    config: Any,
    runner: Any,
    factory: Callable[..., Any] | None,
    root: Path | None,
    guard: Any,
    *,
    is_full_long_tang: bool = False,
) -> Any:
    """Run BookOrchestrator strictly inside a verified benchmark root with quota guard."""
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.agy import AgyRunner

    from .access import physical

    if root is None or guard is None:
        raise ValueError("invalid workspace or guard")
    if not isinstance(runner, AgyRunner):
        raise ValueError("runner must preserve AgyRunner quota protection")
    resolved_root = physical(root, root).resolve(strict=True)
    if config.workspace_root.resolve(strict=True) != resolved_root:
        raise ValueError("invalid workspace or guard")
    if is_full_long_tang and getattr(config, "seed_chapters", 0) != 3:
        raise ValueError("Long Tang 1-60 must keep seed_chapters=3 (not slice seed=0)")
    return BookOrchestrator(
        runner=runner,
        hybrid_factory=factory,
        quota_guard=guard,
    ).start(config)


class SegmentLedgerChain:
    """Continue benchmark usage across resumed segments using immutable receipts."""

    def __init__(self, segments_dir: Path) -> None:
        self.segments_dir = Path(segments_dir)
        self.segments_dir.mkdir(parents=True, exist_ok=True)
        self._sealed_receipts: list[tuple[Path, str]] = []
        self._seen_run_ids: set[str] = set()

    def seal_segment(
        self,
        *,
        run_id: str,
        rows: Sequence[Mapping[str, Any]],
        ambiguous_send: bool = False,
    ) -> str:
        """Seal one segment's turn rows; fail closed on ambiguous sends or bad usage."""
        if not run_id or run_id in self._seen_run_ids:
            raise ValueError("duplicate or missing segment run_id")
        if ambiguous_send:
            raise ValueError("usage_unknown")

        by_category: dict[str, dict[str, int]] = {
            cat: {k: 0 for k in (*_REQUIRED_USAGE, _THINKING)} for cat in _CATEGORIES
        }
        unknown_rows = 0
        for row in rows:
            cat = str(row.get("category") or "production")
            if cat not in _CATEGORIES:
                raise ValueError(f"unknown usage category: {cat!r}")
            if row.get("usage_unknown") is True:
                unknown_rows += 1
                continue
            counters = _checked_usage(row.get("usage"))
            if counters is None:
                unknown_rows += 1
                continue
            for key in _REQUIRED_USAGE:
                by_category[cat][key] += counters[key]
            by_category[cat][_THINKING] += counters.get(_THINKING, 0)

        if unknown_rows > 0:
            raise ValueError("usage_unknown")

        index = len(self._sealed_receipts) + 1
        parent_sha = self._sealed_receipts[-1][1] if self._sealed_receipts else None
        payload = {
            "segment_index": index,
            "run_id": run_id,
            "parent_segment_sha256": parent_sha,
            "turn_count": len(rows),
            "by_category": by_category,
        }
        path = self.segments_dir / f"segment-{index:04d}-receipt.json"
        digest = seal(path, payload)
        self._sealed_receipts.append((path, digest))
        self._seen_run_ids.add(run_id)
        return digest

    def reconcile_all(
        self, expected_production_total: int | None = None
    ) -> dict[str, Any]:
        """Verify every sealed segment link and sum totals separated by category."""
        if not self._sealed_receipts:
            raise ValueError("usage_unknown")
        totals: dict[str, dict[str, int]] = {
            cat: {k: 0 for k in (*_REQUIRED_USAGE, _THINKING)} for cat in _CATEGORIES
        }
        expected_parent: str | None = None
        seen_runs: set[str] = set()
        for idx, (path, digest) in enumerate(self._sealed_receipts, start=1):
            data = verify(path, digest)
            if (
                data.get("segment_index") != idx
                or data.get("parent_segment_sha256") != expected_parent
                or data.get("run_id") in seen_runs
            ):
                raise ValueError("usage_unknown")
            seen_runs.add(str(data["run_id"]))
            for cat in _CATEGORIES:
                cat_map = data["by_category"][cat]
                for key in (*_REQUIRED_USAGE, _THINKING):
                    val = _count(cat_map.get(key))
                    if val is None:
                        raise ValueError("usage_unknown")
                    totals[cat][key] += val
            expected_parent = digest
        if (
            expected_production_total is not None
            and totals["production"]["total_tokens"] != expected_production_total
        ):
            raise ValueError("usage_unknown")
        return {
            "segments": len(self._sealed_receipts),
            "by_category": totals,
            "production_total_tokens": totals["production"]["total_tokens"],
        }


class LegacyAUsageAdapter:
    """Checkout-A (f415b4d) compatible usage sidecar using raw on_event/send_turn.

    Does NOT depend on B-only turn_observer or tracer.record_native_turn.
    Fails closed (``usage_unknown``) on timeouts, cancellations, missing
    ``cumulative_usage``, backward counters, or unclosed turns.
    """

    def __init__(self, inner_runner: Any, sidecar_path: Path) -> None:
        self.inner = inner_runner
        self.sidecar_path = Path(sidecar_path)
        self.sidecar_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._next_sid = 0
        self._pending = 0
        self._rows: list[dict[str, Any]] = []
        self._invalid = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def _next_session_id(self) -> int:
        with self._lock:
            self._next_sid += 1
            return self._next_sid

    def _record_row(self, row: dict[str, Any]) -> None:
        with self._lock:
            self._rows.append(row)
            with self.sidecar_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
                fh.flush()

    def open_translation_session(self, *, on_event=None, model=None, **kwargs):
        sid = self._next_session_id()
        seen_events: list[str] = []

        def _tap(event: dict[str, Any]) -> None:
            if isinstance(event, dict) and isinstance(event.get("event"), str):
                seen_events.append(event["event"])
            if on_event is not None:
                on_event(event)

        session = self.inner.open_translation_session(
            on_event=_tap, model=model, **kwargs
        )
        adapter = self
        prev_cum: dict[str, int] | None = {k: 0 for k in (*_REQUIRED_USAGE, _THINKING)}
        turn_no = 0
        orig_send = session.send_turn

        def _wrapped_send(prompt: str, *args: Any, **send_kwargs: Any):
            nonlocal prev_cum, turn_no
            turn_no += 1
            this_turn = turn_no
            started = datetime.now(UTC)
            with adapter._lock:
                adapter._pending += 1
            res = None
            try:
                res = orig_send(prompt, *args, **send_kwargs)
                return res
            finally:
                with adapter._lock:
                    adapter._pending -= 1
                if (
                    res is None
                    or getattr(res, "timed_out", False)
                    or getattr(res, "cancelled", False)
                ):
                    delta = None
                    prev_cum = None
                    with adapter._lock:
                        adapter._invalid = True
                else:
                    data = (
                        res.data if isinstance(getattr(res, "data", None), dict) else {}
                    )
                    cum = _checked_usage(data.get("cumulative_usage"))
                    if cum is None or prev_cum is None:
                        delta = None
                        prev_cum = None
                        with adapter._lock:
                            adapter._invalid = True
                    elif any(cum[k] < prev_cum[k] for k in cum):
                        delta = None
                        prev_cum = None
                        with adapter._lock:
                            adapter._invalid = True
                    else:
                        delta = {k: cum[k] - prev_cum[k] for k in _REQUIRED_USAGE}
                        if _THINKING in cum:
                            delta[_THINKING] = cum[_THINKING] - prev_cum.get(
                                _THINKING, 0
                            )
                        prev_cum = {
                            **prev_cum,
                            **cum,
                        }
                adapter._record_row(
                    {
                        "category": "production",
                        "phase": "translate",
                        "model": model,
                        "session": sid,
                        "turn": this_turn,
                        "started_at": started.isoformat(),
                        "usage": delta,
                        "usage_unknown": delta is None,
                        "event_count": len(seen_events),
                    }
                )

        session.send_turn = _wrapped_send
        return session

    def run_phase(self, *, phase: str, model: str | None = None, **kwargs):
        sid = self._next_session_id()
        started = datetime.now(UTC)
        with self._lock:
            self._pending += 1
        res = None
        try:
            res = self.inner.run_phase(phase=phase, model=model, **kwargs)
            return res
        finally:
            with self._lock:
                self._pending -= 1
            data = res.data if res is not None and isinstance(res.data, dict) else {}
            usage = (
                None
                if (
                    res is None
                    or getattr(res, "timed_out", False)
                    or getattr(res, "cancelled", False)
                )
                else _checked_usage(data.get("usage"))
            )
            if usage is None:
                with self._lock:
                    self._invalid = True
            self._record_row(
                {
                    "category": "production",
                    "phase": phase,
                    "model": model,
                    "session": sid,
                    "turn": 1,
                    "started_at": started.isoformat(),
                    "usage": usage,
                    "usage_unknown": usage is None,
                }
            )

    def reconcile(self) -> int:
        with self._lock:
            if self._invalid or self._pending > 0:
                raise ValueError("usage_unknown")
            rows = list(self._rows)
        total = 0
        for row in rows:
            counters = _checked_usage(row.get("usage"))
            if row.get("usage_unknown") is True or counters is None:
                raise ValueError("usage_unknown")
            total += counters["total_tokens"]
        return total
