"""Single-writer streaming QA coordinator for easy hybrid translation runs."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
import json
from pathlib import Path
import queue
import threading
from typing import Any

from dich_truyen_agent.orchestrator.final_qa import (
    DEFAULT_QA_BATCH_MAX_CHAPTERS,
    DEFAULT_QA_BATCH_MAX_CJK,
    _translation_path,
    audit_easy_batch_in_memory,
)
from dich_truyen_agent.orchestrator.qa_alignment import (
    dedup_leading_chapter_headers,
)
from dich_truyen_agent.qa_transaction import begin_revision, commit_revision
from dich_truyen_agent.storage import atomic_write_text, sha256_file

PRE_QA_SNAPSHOTS_DIRNAME = "pre_qa_snapshots"
_PAUSE_STATUSES = frozenset({"paused", "quota_wait_5h"})
_MAX_GLOSSARY_LINES = 200


def should_enable_streaming_qa(
    config: Any,
    *,
    is_easy_managed: bool,
    agy_runner: Any,
) -> bool:
    """Return True when single-writer streaming QA should run during translate."""
    if not is_easy_managed or config is None:
        return False
    if agy_runner is None or not hasattr(agy_runner, "open_translation_session"):
        return False
    if getattr(config, "stop_after", None) in ("crawl", "translate"):
        return False
    if getattr(config, "qa_repair_manifest", None) is not None:
        return False
    qa_repair_mode = getattr(config, "qa_repair", None)
    effective_qa_repair = qa_repair_mode or ("auto" if is_easy_managed else None)
    return effective_qa_repair == "auto"


def save_pre_qa_snapshot(run_dir: Path, chapter_id: int, text: str) -> Path:
    """Atomically save a pre-QA chapter snapshot once (never overwrites existing)."""
    snap_path = (
        Path(run_dir) / PRE_QA_SNAPSHOTS_DIRNAME / f"ch-{int(chapter_id):04d}.txt"
    )
    if snap_path.exists():
        return snap_path
    atomic_write_text(snap_path, text)
    return snap_path


def _combine_glossary_excerpts(batch: list[dict[str, Any]]) -> str:
    seen: set[str] = set()
    lines: list[str] = []
    for item in batch:
        excerpt = str(item.get("gloss_excerpt") or "")
        for raw_ln in excerpt.splitlines():
            ln = raw_ln.strip()
            if not ln or ln in seen:
                continue
            seen.add(ln)
            lines.append(ln)
            if len(lines) >= _MAX_GLOSSARY_LINES:
                return "\n".join(lines)
    return "\n".join(lines)


@dataclass
class InMemoryQABatchResult:
    """Pure-RAM result emitted by a background streaming QA worker."""

    batch_id: int
    cids: list[int]
    expected_sha256: dict[int, str]
    status: str
    error_code: str | None = None
    patched_texts: dict[int, str] = field(default_factory=dict)
    audited_cids: list[int] = field(default_factory=list)
    clean_or_repaired_cids: list[int] = field(default_factory=list)
    invocations: list[dict[str, Any]] = field(default_factory=list)


class StreamingEasyQACoordinator:
    """Overlaps pure-RAM agy bilingual QA with local translation using a single writer.

    Background workers execute ``audit_easy_batch_in_memory`` only and never touch
    workspace files, provenance JSON, ``qa_transaction``, or ``tracer``.
    Only the main thread commits revisions, records invocations, updates
    ``reports/easy-provenance.json``, and resolves findings in ``RoutingStore``.
    """

    def __init__(
        self,
        workspace_root: Path,
        run_dir: Path,
        store: Any,
        scope_digest: str,
        epoch: int,
        agy_batch_call: Callable[..., dict[str, Any]],
        model: str,
        style_name: str,
        tone: str,
        tracer: Any = None,
        max_workers: int = 2,
        max_chapters: int = DEFAULT_QA_BATCH_MAX_CHAPTERS,
        max_cjk: int = DEFAULT_QA_BATCH_MAX_CJK,
    ) -> None:
        self.workspace_root = Path(workspace_root)
        self.run_dir = Path(run_dir)
        self.store = store
        self.scope_digest = str(scope_digest or "")
        self.epoch = int(epoch)
        self.agy_batch_call = agy_batch_call
        self.model = str(model)
        self.style_name = str(style_name or "")
        self.tone = str(tone or "")
        self.tracer = tracer
        self.max_workers = max(1, int(max_workers))
        self.max_chapters = max(1, int(max_chapters))
        self.max_cjk = max(1, int(max_cjk))

        self._lock = threading.Lock()
        self._quota_stop: dict[str, Any] | None = None
        self._completed_queue: queue.Queue[InMemoryQABatchResult] = queue.Queue()
        self._pending: list[dict[str, Any]] = []
        self._pending_cjk = 0
        self._next_batch_id = 1
        self._executor: ThreadPoolExecutor | None = None
        self._futures: list[Future[None]] = []
        self._revisions: list[str] = []
        self._audited_cids: set[int] = set()
        self._closed = False
        self._cached_drain_result: dict[str, Any] | None = None

    def has_quota_stop(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._quota_stop) if self._quota_stop is not None else None

    def _record_quota_stop(self, status: str, error_code: str | None) -> None:
        with self._lock:
            if self._quota_stop is None:
                self._quota_stop = {
                    "status": str(status),
                    "error_code": error_code,
                }

    def enqueue_chapter(
        self,
        chapter_id: int,
        raw: str,
        vi: str,
        promoted_sha256: str,
        cjk: int,
        revision: str,
        gloss_excerpt: str,
        rejected_aliases: set[str] | list[str] | tuple[str, ...],
        is_note: bool = False,
    ) -> None:
        """Save pre-QA snapshot and buffer non-note chapter for streaming QA."""
        cid = int(chapter_id)
        save_pre_qa_snapshot(self.run_dir, cid, vi)
        if is_note or self._closed or self.has_quota_stop() is not None:
            return

        ch_cjk = max(0, int(cjk))
        if self._pending and self._pending_cjk + ch_cjk > self.max_cjk:
            self._submit_pending()
            if self.has_quota_stop() is not None:
                return

        raw_clean = dedup_leading_chapter_headers(raw or "")
        self._pending.append(
            {
                "chapter_id": cid,
                "raw": raw_clean,
                "vi": vi,
                "cjk": ch_cjk,
                "is_note": False,
                "promoted_sha256": str(promoted_sha256),
                "revision": str(revision or "easy-v2"),
                "gloss_excerpt": str(gloss_excerpt or ""),
                "rejected_aliases": {
                    str(a).strip() for a in (rejected_aliases or ()) if str(a).strip()
                },
            }
        )
        self._pending_cjk += ch_cjk

        if len(self._pending) >= self.max_chapters or self._pending_cjk >= self.max_cjk:
            self._submit_pending()

    def _submit_pending(self) -> None:
        if not self._pending or self._closed or self.has_quota_stop() is not None:
            return

        batch = self._pending
        self._pending = []
        self._pending_cjk = 0

        batch_id = self._next_batch_id
        self._next_batch_id += 1
        cids = [int(ch["chapter_id"]) for ch in batch]
        expected_sha256 = {
            int(ch["chapter_id"]): str(ch["promoted_sha256"]) for ch in batch
        }
        chapter_revisions = {int(ch["chapter_id"]): str(ch["revision"]) for ch in batch}
        gloss_excerpt = _combine_glossary_excerpts(batch)
        rejected_aliases: set[str] = set()
        for ch in batch:
            rejected_aliases.update(ch.get("rejected_aliases") or ())

        batch_input = [
            {
                "chapter_id": int(ch["chapter_id"]),
                "raw": ch["raw"],
                "vi": ch["vi"],
                "cjk": int(ch["cjk"]),
                "is_note": False,
            }
            for ch in batch
        ]

        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=self.max_workers)

        def _worker() -> None:
            if self.has_quota_stop() is not None:
                return
            try:
                res = audit_easy_batch_in_memory(
                    batch_input,
                    gloss_excerpt=gloss_excerpt,
                    rejected_aliases=rejected_aliases,
                    style_name=self.style_name,
                    tone=self.tone,
                    agy_batch_call=self.agy_batch_call,
                    model=self.model,
                    batch_id=batch_id,
                    chapter_revisions=chapter_revisions,
                )
            except Exception as exc:
                self._completed_queue.put(
                    InMemoryQABatchResult(
                        batch_id=batch_id,
                        cids=cids,
                        expected_sha256=expected_sha256,
                        status="error",
                        error_code=type(exc).__name__,
                    )
                )
                return

            status = str(res.get("status") or "error")
            error_code = res.get("error_code")
            if status in _PAUSE_STATUSES:
                self._record_quota_stop(status, error_code)

            self._completed_queue.put(
                InMemoryQABatchResult(
                    batch_id=batch_id,
                    cids=cids,
                    expected_sha256=expected_sha256,
                    status=status,
                    error_code=error_code,
                    patched_texts={
                        int(k): str(v)
                        for k, v in (res.get("patched_texts") or {}).items()
                    },
                    audited_cids=[int(c) for c in (res.get("audited_cids") or [])],
                    clean_or_repaired_cids=[
                        int(c) for c in (res.get("clean_or_repaired_cids") or [])
                    ],
                    invocations=list(res.get("invocations") or []),
                )
            )

        self._futures.append(self._executor.submit(_worker))

    def _trace_invocations(self, invocations: list[dict[str, Any]]) -> None:
        if self.tracer is None or not hasattr(self.tracer, "record_invocation"):
            return
        for inv in invocations:
            try:
                self.tracer.record_invocation(inv)
            except Exception:
                pass

    def _stamp_provenance(self, sha_updates: dict[int, str]) -> None:
        if not sha_updates:
            return
        prov_path = self.workspace_root / "reports" / "easy-provenance.json"
        if not prov_path.is_file():
            return
        try:
            loaded = json.loads(prov_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(loaded, dict):
            return
        changed = False
        for cid, new_sha in sha_updates.items():
            entry = loaded.get(str(cid))
            if isinstance(entry, dict):
                entry["qa_audited_sha256"] = new_sha
                changed = True
        if changed:
            atomic_write_text(prov_path, json.dumps(loaded, indent=2, sort_keys=True))

    def commit_ready_batches(self) -> int:
        """Drain completed QA results on the main thread and commit safely."""
        committed = 0
        while True:
            try:
                item = self._completed_queue.get_nowait()
            except queue.Empty:
                break

            self._trace_invocations(item.invocations)

            if item.status in _PAUSE_STATUSES:
                self._record_quota_stop(item.status, item.error_code)
                continue
            if item.status != "ok":
                continue

            verified_cids: set[int] = set()
            replacements: dict[int, str] = {}
            for cid in sorted(set(item.audited_cids) | set(item.patched_texts)):
                expected = item.expected_sha256.get(cid)
                if not expected:
                    continue
                tf = _translation_path(self.workspace_root, cid)
                if not tf.is_file() or sha256_file(tf) != expected:
                    continue
                verified_cids.add(cid)
                if cid in item.patched_texts:
                    replacements[cid] = item.patched_texts[cid]

            if replacements:
                rev = begin_revision(
                    self.workspace_root,
                    {
                        "group_id": f"streaming-qa-{item.batch_id}",
                        "scope_digest": self.scope_digest,
                        "epoch": self.epoch,
                    },
                    replacements,
                )
                commit_revision(self.workspace_root, rev)
                self._revisions.append(rev)

            sha_updates: dict[int, str] = {}
            audited_verified: list[int] = []
            for cid in sorted(set(item.audited_cids)):
                if cid not in verified_cids:
                    continue
                tf = _translation_path(self.workspace_root, cid)
                if tf.is_file():
                    sha_updates[cid] = sha256_file(tf)
                    audited_verified.append(cid)

            if sha_updates:
                self._stamp_provenance(sha_updates)
                self._audited_cids.update(audited_verified)

            clean_verified = sorted(
                {int(c) for c in item.clean_or_repaired_cids} & verified_cids
            )
            if (
                clean_verified
                and self.store is not None
                and self.scope_digest
                and hasattr(self.store, "resolve_findings")
            ):
                self.store.resolve_findings(self.scope_digest, clean_verified)

            committed += 1
        return committed

    def finish_and_drain(self) -> dict[str, Any]:
        """Flush final tail (if not quota-stopped), wait, commit, and shut down."""
        if self._closed and self._cached_drain_result is not None:
            return dict(self._cached_drain_result)

        if self.has_quota_stop() is None:
            self._submit_pending()
        else:
            self._pending.clear()
            self._pending_cjk = 0

        if self._futures:
            wait(self._futures)

        self.commit_ready_batches()

        q_stop = self.has_quota_stop()
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=bool(q_stop))
            self._executor = None
        self._closed = True

        result = {
            "status": str(q_stop["status"]) if q_stop is not None else "ok",
            "error_code": q_stop.get("error_code") if q_stop is not None else None,
            "revisions": list(self._revisions),
            "audited_cids": sorted(self._audited_cids),
        }
        self._cached_drain_result = result
        return dict(result)
