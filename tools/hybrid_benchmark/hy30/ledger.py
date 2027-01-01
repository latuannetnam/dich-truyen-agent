"""Durable single-writer SQLite ledger and atomic events.jsonl exporter for hy30."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import queue
import sqlite3
import sys
import threading
from typing import Any

from dich_truyen_agent.storage import atomic_write_text

VALID_STATES: tuple[str, ...] = ("intent", "result", "promote_intent", "committed")
_STATE_ORDER: dict[str, int] = {s: idx for idx, s in enumerate(VALID_STATES)}
_ALLOWED_PREV: dict[str, frozenset[str | None]] = {
    "intent": frozenset({None}),
    "result": frozenset({"intent"}),
    "promote_intent": frozenset({"result"}),
    "committed": frozenset({"promote_intent"}),
}


def make_key(
    run: str,
    machine: str,
    phase: str,
    block: str,
    branch: str,
    chapter: int,
    span: str,
    operation: str,
    attempt: int,
) -> str:
    """Build canonical JSON-array ledger key."""
    return json.dumps(
        [
            str(run),
            str(machine),
            str(phase),
            str(block),
            str(branch),
            int(chapter),
            str(span),
            str(operation),
            int(attempt),
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _ensure_schema(db: sqlite3.Connection) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS log (k TEXT, s TEXT, v TEXT, PRIMARY KEY(k, s))"
    )


def record(
    db: sqlite3.Connection,
    key: str,
    state: str,
    payload: dict[str, Any],
) -> bool:
    """Append one monotonic state record inside a transaction; return False if identical."""
    if state not in _STATE_ORDER:
        raise ValueError(f"invalid ledger state: {state!r}")
    raw = json.dumps(payload, sort_keys=True, allow_nan=False, separators=(",", ":"))
    with db:
        _ensure_schema(db)
        row = db.execute("SELECT v FROM log WHERE k=? AND s=?", (key, state)).fetchone()
        if row is not None:
            if row[0] != raw:
                raise ValueError("conflicting retry")
            return False
        existing_states = {
            r[0] for r in db.execute("SELECT s FROM log WHERE k=?", (key,)).fetchall()
        }
        latest_state = (
            max(existing_states, key=lambda s: _STATE_ORDER[s])
            if existing_states
            else None
        )
        if latest_state not in _ALLOWED_PREV[state]:
            raise ValueError(
                f"invalid transition for {key}: {latest_state!r} -> {state!r}"
            )
        db.execute("INSERT INTO log VALUES (?,?,?)", (key, state, raw))
    return True


class _ProcessLock:
    """Single-process exclusive advisory file lock for ledger.sqlite."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fp: Any = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fp = self.path.open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                fp.seek(0)
                if self.path.stat().st_size == 0:
                    fp.write(b"0")
                    fp.flush()
                fp.seek(0)
                msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fp.close()
            raise RuntimeError(f"ledger lock already held: {self.path}") from exc
        self._fp = fp

    def release(self) -> None:
        if self._fp is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                self._fp.seek(0)
                msvcrt.locking(self._fp.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fp.fileno(), fcntl.LOCK_UN)
        finally:
            self._fp.close()
            self._fp = None


class Ledger:
    """Single-writer durable ledger backed by ledger.sqlite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = _ProcessLock(self.db_path.with_suffix(".lock"))
        self._lock.acquire()
        self._queue: queue.Queue[
            tuple[str, str, dict[str, Any], threading.Event, list[Any]] | None
        ] = queue.Queue()
        self._ready = threading.Event()
        self._init_error: BaseException | None = None
        self._writer = threading.Thread(target=self._run_writer, daemon=True)
        self._writer.start()
        self._ready.wait()
        if self._init_error is not None:
            self._lock.release()
            raise self._init_error

    def _run_writer(self) -> None:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path)
            with conn:
                _ensure_schema(conn)
        except BaseException as exc:
            self._init_error = exc
            self._ready.set()
            return
        self._ready.set()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                key, state, payload, done, box = item
                try:
                    box.append((record(conn, key, state, payload), None))
                except BaseException as exc:
                    box.append((None, exc))
                finally:
                    done.set()
        finally:
            conn.close()

    def record(self, key: str, state: str, payload: dict[str, Any]) -> bool:
        """Queue one record through the single writer and wait for commit."""
        done = threading.Event()
        box: list[Any] = []
        self._queue.put((key, state, payload, done, box))
        done.wait()
        result, exc = box[0]
        if exc is not None:
            raise exc
        return bool(result)

    def _read_rows(self) -> list[tuple[int, str, str, dict[str, Any]]]:
        conn = sqlite3.connect(self.db_path)
        try:
            _ensure_schema(conn)
            rows = conn.execute(
                "SELECT rowid, k, s, v FROM log ORDER BY rowid ASC"
            ).fetchall()
        finally:
            conn.close()
        return [(rid, k, s, json.loads(v)) for rid, k, s, v in rows]

    def states_by_key(self) -> dict[str, dict[str, dict[str, Any]]]:
        grouped: dict[str, dict[str, dict[str, Any]]] = {}
        for _rid, k, s, payload in self._read_rows():
            grouped.setdefault(k, {})[s] = payload
        return grouped

    def reconcile_resume(
        self,
        *,
        promoted_hashes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Classify incomplete ledger keys without blind retries or double-counting."""
        promoted_hashes = promoted_hashes or {}
        unknown_usage: list[str] = []
        committed_recovered: list[str] = []
        pending_promote: list[str] = []
        paused_keys: list[str] = []

        for key, states in self.states_by_key().items():
            if "intent" in states and "result" not in states:
                unknown_usage.append(key)
            elif "result" in states and states["result"].get("unknown_usage"):
                unknown_usage.append(key)
            elif "result" in states and states["result"].get("status") in {
                "paused",
                "quota_wait_5h",
            }:
                paused_keys.append(key)
            elif "promote_intent" in states and "committed" not in states:
                expected = states["promote_intent"].get("output_digest")
                actual = promoted_hashes.get(key)
                if actual is not None:
                    if not expected or actual != expected:
                        raise ValueError(
                            f"post-rename hash mismatch for {key}: {actual!r} != {expected!r}"
                        )
                    self.record(
                        key,
                        "committed",
                        {
                            "output_digest": actual,
                            "recovered": True,
                        },
                    )
                    committed_recovered.append(key)
                else:
                    pending_promote.append(key)

        return {
            "unknown_usage": sorted(unknown_usage),
            "committed_recovered": sorted(committed_recovered),
            "pending_promote": sorted(pending_promote),
            "paused_keys": sorted(paused_keys),
        }

    def summarize_usage_and_time(self) -> dict[str, Any]:
        """Aggregate tokens and active seconds once per unique key from result rows."""
        total_tokens = 0
        total_seconds = 0.0
        unknown_keys: list[str] = []
        for key, states in self.states_by_key().items():
            if "intent" in states and "result" not in states:
                unknown_keys.append(key)
                continue
            res = states.get("result")
            if res is None:
                continue
            if res.get("unknown_usage"):
                unknown_keys.append(key)
                continue
            total_tokens += int(res.get("tokens") or 0)
            total_seconds += float(res.get("seconds") or 0.0)
        return {
            "tokens": total_tokens,
            "seconds": total_seconds,
            "unknown_usage_keys": sorted(unknown_keys),
        }

    def export_events_jsonl(self, out_path: Path) -> str:
        """Atomically export events ordered by rowid; return SHA-256 of output."""
        lines = [
            json.dumps(
                {"rowid": rid, "key": json.loads(k), "state": s, "payload": payload},
                sort_keys=True,
                allow_nan=False,
                separators=(",", ":"),
                ensure_ascii=False,
            )
            for rid, k, s, payload in self._read_rows()
        ]
        content = "\n".join(lines) + ("\n" if lines else "")
        atomic_write_text(out_path, content)
        return sha256(content.encode("utf-8")).hexdigest()

    def close(self) -> None:
        self._queue.put(None)
        self._writer.join(timeout=5.0)
        self._lock.release()

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
