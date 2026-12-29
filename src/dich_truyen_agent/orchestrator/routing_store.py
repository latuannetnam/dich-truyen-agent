"""Authoritative SQLite decision ledger and atomic projections for v2.12 routing.

All tables live inside ``run_dir/checkpoint.sqlite`` under the ``v2120_``
namespace. Chapter prose is strictly forbidden in SQLite rows, audit logs,
``routing.jsonl``, ``difficulty.yaml``, and workspace pointers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from typing import Any

import yaml

from dich_truyen_agent.storage import atomic_write_text

_FORBIDDEN_CONTENT_KEYS: frozenset[str] = frozenset(
    {
        "raw",
        "raw_text",
        "text",
        "body",
        "content",
        "translation",
        "vi",
        "vi_text",
        "source_text",
        "prompt",
        "messages",
        "proposed_text",
    }
)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _assert_no_content(obj: Any, path: str = "$") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k) in _FORBIDDEN_CONTENT_KEYS:
                raise ValueError(
                    f"chapter prose key {k!r} is forbidden in routing store at {path}"
                )
            _assert_no_content(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _assert_no_content(item, f"{path}[{idx}]")


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _digest(payload: Any) -> str:
    return sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def make_op_key(
    scope_digest: str,
    epoch: int,
    chapter_id: int,
    phase: str,
    attempt: int,
    input_hash: str,
) -> str:
    """Build a stable byte-key hash from immutable operation coordinates."""
    raw = (
        f"{scope_digest}|{int(epoch)}|{int(chapter_id)}|{phase}|"
        f"{int(attempt)}|{input_hash}"
    ).encode()
    return sha256(raw).hexdigest()


class RoutingStore:
    """Transactional decision store backed by ``run_dir/checkpoint.sqlite``."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.run_dir / "checkpoint.sqlite"
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS v2120_operations (
                    op_key TEXT PRIMARY KEY,
                    input_digest TEXT NOT NULL,
                    scope_digest TEXT,
                    epoch INTEGER NOT NULL DEFAULT 0,
                    chapter_id INTEGER,
                    phase TEXT,
                    status TEXT NOT NULL,
                    inputs_json TEXT NOT NULL,
                    result_json TEXT,
                    usage_json TEXT,
                    usage_unknown INTEGER NOT NULL DEFAULT 0,
                    committed INTEGER NOT NULL DEFAULT 0,
                    committed_hash TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v2120_scopes (
                    scope_digest TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v2120_findings (
                    finding_key TEXT PRIMARY KEY,
                    scope_digest TEXT NOT NULL,
                    chapter_id INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    source_hash TEXT,
                    severity TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    resolved INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS v2120_audit_log (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    op_key TEXT,
                    scope_digest TEXT,
                    event TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def reserve(self, key: str, inputs: dict[str, Any]) -> dict[str, Any]:
        """Idempotently reserve an operation key before performing external work."""
        _assert_no_content(inputs)
        input_digest = _digest(inputs)
        inputs_json = _canonical_json(inputs)
        scope_digest = inputs.get("scope_digest")
        epoch = int(inputs.get("epoch", 0))
        chapter_id = inputs.get("chapter_id")
        phase = inputs.get("phase")
        now = _utc_now()

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM v2120_operations WHERE op_key = ?", (key,)
            ).fetchone()
            if row is not None:
                if row["input_digest"] != input_digest:
                    raise ValueError(
                        f"digest mismatch for existing operation key {key!r}"
                    )
                return self._row_to_op(row)
            conn.execute(
                """
                INSERT INTO v2120_operations (
                    op_key, input_digest, scope_digest, epoch, chapter_id, phase,
                    status, inputs_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (
                    key,
                    input_digest,
                    scope_digest,
                    epoch,
                    chapter_id,
                    phase,
                    inputs_json,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO v2120_audit_log (op_key, scope_digest, event, payload_json, created_at)
                VALUES (?, ?, 'reserve', ?, ?)
                """,
                (
                    key,
                    scope_digest,
                    _canonical_json(
                        {
                            "input_digest": input_digest,
                            "chapter_id": chapter_id,
                            "phase": phase,
                            "epoch": epoch,
                        }
                    ),
                    now,
                ),
            )
            conn.commit()
            created = conn.execute(
                "SELECT * FROM v2120_operations WHERE op_key = ?", (key,)
            ).fetchone()
            assert created is not None
            return self._row_to_op(created)

    def get_operation(self, key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM v2120_operations WHERE op_key = ?", (key,)
            ).fetchone()
        return self._row_to_op(row) if row is not None else None

    def finish(
        self,
        key: str,
        result: dict[str, Any],
        *,
        usage: dict[str, Any] | None = None,
        usage_unknown: bool = False,
    ) -> None:
        """Persist validated operation result and usage (keeping unknown distinct from 0)."""
        _assert_no_content(result)
        if usage is not None:
            _assert_no_content(usage)
        now = _utc_now()
        result_json = _canonical_json(result)
        usage_json = _canonical_json(usage) if usage is not None else None
        unknown_flag = (
            1 if (usage_unknown or usage is None and result.get("usage_unknown")) else 0
        )

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM v2120_operations WHERE op_key = ?", (key,)
            ).fetchone()
            if row is None:
                raise KeyError(f"operation key not reserved: {key!r}")
            new_status = "committed" if row["committed"] else "result"
            conn.execute(
                """
                UPDATE v2120_operations
                SET status = ?, result_json = ?, usage_json = ?, usage_unknown = ?, updated_at = ?
                WHERE op_key = ?
                """,
                (new_status, result_json, usage_json, unknown_flag, now, key),
            )
            conn.execute(
                """
                INSERT INTO v2120_audit_log (op_key, scope_digest, event, payload_json, created_at)
                VALUES (?, ?, 'finish', ?, ?)
                """,
                (
                    key,
                    row["scope_digest"],
                    _canonical_json(
                        {
                            "status": new_status,
                            "result_digest": _digest(result),
                            "usage_unknown": bool(unknown_flag),
                        }
                    ),
                    now,
                ),
            )
            conn.commit()

    def commit_chapter(self, key: str, evidence: dict[str, Any]) -> bool:
        """Atomically commit a finished chapter decision exactly once.

        Returns True on first commit, False if already committed with matching digest.
        Raises ValueError if evidence conflicts with an existing commit or reservation.
        """
        _assert_no_content(evidence)
        evidence_hash = _digest(evidence)
        now = _utc_now()

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM v2120_operations WHERE op_key = ?", (key,)
            ).fetchone()
            if row is None:
                raise KeyError(f"operation key not reserved: {key!r}")
            if row["committed"]:
                if row["committed_hash"] != evidence_hash:
                    raise ValueError(
                        f"committed evidence mismatch for operation key {key!r}"
                    )
                return False
            if row["input_digest"] != evidence_hash and evidence.get("input_hash"):
                # Allow commit evidence to extend reservation inputs as long as core hashes match.
                saved_inputs = json.loads(row["inputs_json"])
                for check_field in ("scope_digest", "chapter_id", "input_hash"):
                    if (
                        check_field in saved_inputs
                        and check_field in evidence
                        and saved_inputs[check_field] != evidence[check_field]
                    ):
                        raise ValueError(
                            f"evidence field {check_field!r} mismatch for key {key!r}"
                        )

            scope_digest = evidence.get("scope_digest") or row["scope_digest"]
            conn.execute(
                """
                UPDATE v2120_operations
                SET status = 'committed', committed = 1, committed_hash = ?, updated_at = ?
                WHERE op_key = ?
                """,
                (evidence_hash, now, key),
            )
            if scope_digest:
                scope_row = conn.execute(
                    "SELECT state_json FROM v2120_scopes WHERE scope_digest = ?",
                    (scope_digest,),
                ).fetchone()
                state = json.loads(scope_row["state_json"]) if scope_row else {}
                state.setdefault("scope_digest", scope_digest)
                state.setdefault("epoch", int(row["epoch"]))
                state.setdefault("locked_engine", None)
                state.setdefault("streak", 0)
                state.setdefault("overrides", [])
                state.setdefault("confirmation_pending", None)
                if "chapter_id" in evidence and evidence["chapter_id"] is not None:
                    prev = state.get("last_committed_chapter")
                    cid = int(evidence["chapter_id"])
                    state["last_committed_chapter"] = (
                        cid if prev is None else max(int(prev), cid)
                    )
                for field in (
                    "locked_engine",
                    "streak",
                    "epoch",
                    "effective_engine",
                    "requested_engine",
                    "policy_digest",
                    "route_decision",
                    "seed_completed",
                    "audit_count",
                    "first_fail_chapter",
                    "confirmation_pending",
                ):
                    if field in evidence:
                        state[field] = evidence[field]
                conn.execute(
                    """
                    INSERT INTO v2120_scopes (scope_digest, state_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(scope_digest) DO UPDATE
                    SET state_json = excluded.state_json, updated_at = excluded.updated_at
                    """,
                    (scope_digest, _canonical_json(state), now),
                )
            conn.execute(
                """
                INSERT INTO v2120_audit_log (op_key, scope_digest, event, payload_json, created_at)
                VALUES (?, ?, 'commit', ?, ?)
                """,
                (
                    key,
                    scope_digest,
                    _canonical_json({"evidence_hash": evidence_hash}),
                    now,
                ),
            )
            conn.commit()
            return True

    def append_audit(
        self,
        scope: str,
        event: str,
        payload: dict[str, Any],
        *,
        op_key: str | None = None,
    ) -> None:
        """Append a content-free audit event to ``v2120_audit_log``."""
        _assert_no_content(payload)
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO v2120_audit_log (op_key, scope_digest, event, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (op_key, scope, str(event), _canonical_json(payload), now),
            )
            conn.commit()

    def update_scope_state(self, scope: str, updates: dict[str, Any]) -> dict[str, Any]:
        """Merge content-free scope metadata atomically inside SQLite."""
        _assert_no_content(updates)
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT state_json FROM v2120_scopes WHERE scope_digest = ?", (scope,)
            ).fetchone()
            state = json.loads(row["state_json"]) if row else {"scope_digest": scope}
            state.update(updates)
            state["scope_digest"] = scope
            conn.execute(
                """
                INSERT INTO v2120_scopes (scope_digest, state_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(scope_digest) DO UPDATE
                SET state_json = excluded.state_json, updated_at = excluded.updated_at
                """,
                (scope, _canonical_json(state), now),
            )
            conn.commit()
        return state

    def record_finding(
        self,
        *,
        scope_digest: str,
        chapter_id: int,
        content_hash: str,
        source_hash: str | None,
        severity: str,
        reason_code: str,
        payload: dict[str, Any],
    ) -> str:
        """Persist a hash-bound QA finding without chapter prose (idempotent)."""
        _assert_no_content(payload)
        finding_key = _digest(
            {
                "scope": scope_digest,
                "chapter_id": int(chapter_id),
                "content_hash": content_hash,
                "severity": severity,
                "reason_code": reason_code,
                "payload": payload,
            }
        )
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO v2120_findings (
                    finding_key, scope_digest, chapter_id, content_hash, source_hash,
                    severity, reason_code, payload_json, resolved, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    finding_key,
                    scope_digest,
                    int(chapter_id),
                    content_hash,
                    source_hash,
                    severity,
                    reason_code,
                    _canonical_json(payload),
                    now,
                ),
            )
            conn.commit()
        return finding_key

    def resolve_findings(self, scope: str, chapter_ids: list[int]) -> int:
        """Mark open ``v2120_findings`` rows resolved for repaired/clean chapters."""
        cids = sorted({int(c) for c in chapter_ids})
        if not scope or not cids:
            return 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            resolved_count = 0
            for cid in cids:
                cur = conn.execute(
                    """
                    UPDATE v2120_findings
                    SET resolved = 1
                    WHERE scope_digest = ? AND chapter_id = ? AND resolved = 0
                    """,
                    (scope, cid),
                )
                resolved_count += int(cur.rowcount or 0)
            conn.commit()
        return resolved_count

    def list_findings(
        self,
        scope: str,
        *,
        chapter_id: int | None = None,
        content_hash: str | None = None,
        include_resolved: bool = True,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM v2120_findings WHERE scope_digest = ?"
        params: list[Any] = [scope]
        if chapter_id is not None:
            query += " AND chapter_id = ?"
            params.append(int(chapter_id))
        if content_hash is not None:
            query += " AND content_hash = ?"
            params.append(content_hash)
        if not include_resolved:
            query += " AND resolved = 0"
        query += " ORDER BY chapter_id, created_at, finding_key"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            {
                "finding_key": r["finding_key"],
                "scope_digest": r["scope_digest"],
                "chapter_id": r["chapter_id"],
                "content_hash": r["content_hash"],
                "source_hash": r["source_hash"],
                "severity": r["severity"],
                "reason_code": r["reason_code"],
                "payload": json.loads(r["payload_json"]),
                "resolved": bool(r["resolved"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def load(self, scope: str) -> dict[str, Any]:
        """Load authoritative routing state, operations, findings, and usage totals."""
        with self._connect() as conn:
            s_row = conn.execute(
                "SELECT state_json FROM v2120_scopes WHERE scope_digest = ?", (scope,)
            ).fetchone()
            op_rows = conn.execute(
                "SELECT * FROM v2120_operations WHERE scope_digest = ? ORDER BY created_at, op_key",
                (scope,),
            ).fetchall()
            f_rows = conn.execute(
                "SELECT * FROM v2120_findings WHERE scope_digest = ? ORDER BY chapter_id, created_at, finding_key",
                (scope,),
            ).fetchall()

        state = json.loads(s_row["state_json"]) if s_row else {}
        operations = [self._row_to_op(r) for r in op_rows]
        usage_totals: dict[str, int] = {}
        unknown_usage_count = 0
        for op in operations:
            if op["usage_unknown"]:
                unknown_usage_count += 1
            elif isinstance(op["usage"], dict):
                for k, v in op["usage"].items():
                    if isinstance(v, int) and not isinstance(v, bool):
                        usage_totals[k] = usage_totals.get(k, 0) + v

        findings = [
            {
                "finding_key": r["finding_key"],
                "chapter_id": r["chapter_id"],
                "content_hash": r["content_hash"],
                "source_hash": r["source_hash"],
                "severity": r["severity"],
                "reason_code": r["reason_code"],
                "payload": json.loads(r["payload_json"]),
                "resolved": bool(r["resolved"]),
            }
            for r in f_rows
        ]
        return {
            "scope_digest": scope,
            "epoch": state.get("epoch", 0),
            "locked_engine": state.get("locked_engine"),
            "requested_engine": state.get("requested_engine"),
            "effective_engine": state.get("effective_engine"),
            "policy_digest": state.get("policy_digest"),
            "route_decision": state.get("route_decision"),
            "streak": state.get("streak", 0),
            "audit_count": state.get("audit_count", 0),
            "last_committed_chapter": state.get("last_committed_chapter"),
            "seed_completed": state.get("seed_completed", []),
            "confirmation_pending": state.get("confirmation_pending"),
            "overrides": state.get("overrides", []),
            "operations": operations,
            "findings": findings,
            "usage_totals": usage_totals,
            "unknown_usage_count": unknown_usage_count,
            "state": state,
        }

    def ledger_digest(self, scope: str) -> str:
        """Compute deterministic SHA-256 digest of the scope's ledger contents."""
        snapshot = self.load(scope)
        return _digest(snapshot)

    def write_projections(
        self,
        workspace_root: Path,
        scope: str,
        difficulty_summary: dict[str, Any] | None = None,
    ) -> dict[str, Path]:
        """Atomically project routing.jsonl, difficulty.yaml, and workspace pointer."""
        workspace_root = Path(workspace_root)
        if difficulty_summary is not None:
            _assert_no_content(difficulty_summary)
        loaded = self.load(scope)

        # 1. Run-local routing.jsonl
        with self._connect() as conn:
            audit_rows = conn.execute(
                "SELECT seq, op_key, scope_digest, event, payload_json, created_at "
                "FROM v2120_audit_log WHERE scope_digest = ? OR scope_digest IS NULL ORDER BY seq",
                (scope,),
            ).fetchall()
        jsonl_lines = [
            _canonical_json(
                {
                    "seq": r["seq"],
                    "op_key": r["op_key"],
                    "scope_digest": r["scope_digest"],
                    "event": r["event"],
                    "payload": json.loads(r["payload_json"]),
                    "created_at": r["created_at"],
                }
            )
            for r in audit_rows
        ]
        routing_jsonl = self.run_dir / "routing.jsonl"
        atomic_write_text(
            routing_jsonl, ("\n".join(jsonl_lines) + "\n") if jsonl_lines else ""
        )

        # 2. Workspace reports/difficulty.yaml (projection only)
        difficulty_yaml = workspace_root / "reports" / "difficulty.yaml"
        diff_doc = {
            "schema_version": 1,
            "scope_digest": scope,
            "epoch": loaded["epoch"],
            "locked_engine": loaded["locked_engine"],
            "effective_engine": loaded["effective_engine"],
            "route_decision": loaded["route_decision"],
            "streak": loaded["streak"],
            "last_committed_chapter": loaded["last_committed_chapter"],
            "unknown_usage_count": loaded["unknown_usage_count"],
            "summary": difficulty_summary or loaded["state"].get("difficulty_summary"),
            "ledger_digest": self.ledger_digest(scope),
        }
        atomic_write_text(
            difficulty_yaml,
            yaml.safe_dump(diff_doc, allow_unicode=True, sort_keys=True),
        )

        # 3. Workspace routing pointer for cross-run lock inheritance
        pointer_path = workspace_root / "reports" / "routing-pointer.json"
        pointer = {
            "schema_version": 1,
            "scope_digest": scope,
            "run_id": self.run_dir.name,
            "run_dir": str(self.run_dir.resolve()),
            "locked_engine": loaded["locked_engine"],
            "epoch": loaded["epoch"],
            "last_committed_chapter": loaded["last_committed_chapter"],
            "ledger_digest": diff_doc["ledger_digest"],
            "updated_at": _utc_now(),
        }
        atomic_write_text(pointer_path, json.dumps(pointer, indent=2, sort_keys=True))
        return {
            "routing_jsonl": routing_jsonl,
            "difficulty_yaml": difficulty_yaml,
            "pointer": pointer_path,
        }

    def reconstruct_projections(
        self, workspace_root: Path, scope: str
    ) -> dict[str, Path]:
        """Rebuild all derived files solely from SQLite truth after a crash."""
        return self.write_projections(workspace_root, scope)

    @staticmethod
    def load_workspace_lock(workspace_root: Path, scope: str) -> dict[str, Any]:
        """Read authoritative lock state across runs for the same workspace and scope."""
        workspace_root = Path(workspace_root)
        runs_dir = workspace_root / "reports" / "runs"
        locked_engine: str | None = None
        latest_epoch = 0
        latest_chapter: int | None = None
        best_run_id: str | None = None
        if runs_dir.is_dir():
            best_updated = ""
            for child in sorted(runs_dir.iterdir()):
                db = child / "checkpoint.sqlite"
                if not db.is_file():
                    continue
                try:
                    store = RoutingStore(child)
                    data = store.load(scope)
                except (sqlite3.Error, ValueError):
                    continue
                has_activity = bool(
                    data["operations"]
                    or data["locked_engine"]
                    or data["effective_engine"]
                    or data["last_committed_chapter"] is not None
                )
                if not has_activity:
                    continue
                run_updated = str(data["state"].get("updated_at") or "")
                run_epoch = int(data["epoch"])
                if (
                    best_run_id is None
                    or run_epoch > latest_epoch
                    or (run_epoch == latest_epoch and run_updated >= best_updated)
                ):
                    latest_epoch = run_epoch
                    best_updated = run_updated
                    best_run_id = child.name
                    locked_engine = data["locked_engine"]
                    if data["last_committed_chapter"] is not None:
                        latest_chapter = data["last_committed_chapter"]
        return {
            "scope_digest": scope,
            "locked_engine": locked_engine,
            "epoch": latest_epoch,
            "last_committed_chapter": latest_chapter,
            "source_run_id": best_run_id,
        }

    @staticmethod
    def _row_to_op(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "op_key": row["op_key"],
            "input_digest": row["input_digest"],
            "scope_digest": row["scope_digest"],
            "epoch": row["epoch"],
            "chapter_id": row["chapter_id"],
            "phase": row["phase"],
            "status": row["status"],
            "inputs": json.loads(row["inputs_json"]),
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "usage": json.loads(row["usage_json"]) if row["usage_json"] else None,
            "usage_unknown": bool(row["usage_unknown"]),
            "committed": bool(row["committed"]),
            "committed_hash": row["committed_hash"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
