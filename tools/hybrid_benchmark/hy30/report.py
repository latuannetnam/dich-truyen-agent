"""Read-only deterministic replay and allowlisted public reporting for hy30."""

from __future__ import annotations

import json
from math import isfinite
from pathlib import Path
import sqlite3
from typing import Any

from dich_truyen_agent.storage import atomic_write_text

from .decision import evaluate_gate2_local, evaluate_gate3_hybrid
from .evidence import REQUIRED_LINEAGE_FIELDS
from .freeze import digest, read_json
from .metrics import evaluate_operational_gate
from .paired import build_paired_table, summarize_main_pairs
from .suite import BLOCKS

_VALID_STATUSES = frozenset(
    {"pass", "fail", "incomplete", "blocked", "paused", "uncertain", "not_measured"}
)
_VALID_GATES = frozenset(
    {"smoke", "dev", "pilot", "local45", "hybrid45", "mac10", "continuous"}
)
_VALID_VERDICTS = frozenset(
    {"equivalent", "noninferior", "uncertain", "incomplete", "fail"}
)
_VALID_INTERVALS = frozenset({"pending", "equivalent", "noninferior", "uncertain"})
_NUMERIC_EXTRA_FIELDS = frozenset(
    {
        "delta_L",
        "delta_H",
        "errors_L_t",
        "errors_L_g",
        "errors_H_t",
        "errors_H_g",
        "cost_ratio_t_to_a",
        "cost_ratio_g_to_a",
        "throughput_ratio_t_to_g",
        "rescue_t",
        "rescue_g",
    }
)
_PUBLIC_EXTRA_FIELDS = _NUMERIC_EXTRA_FIELDS | frozenset(
    {"verdict", "interval", "unlocks_continuous", "decision_digest"}
)


def _check_finite_or_safe(val: Any) -> Any:
    if isinstance(val, bool) or val is None:
        return val
    if isinstance(val, (int, float)):
        if not isfinite(val):
            raise ValueError("non-finite summary metric")
        return val
    if isinstance(val, str):
        if "/" in val or "\\" in val or ":" in val:
            raise ValueError("path-like string forbidden in public summary")
        return val
    raise ValueError(f"unsupported public summary value type: {type(val).__name__}")


def public_summary(data: dict[str, Any]) -> dict[str, Any]:
    """Extract strictly allowlisted aggregate fields with finite numeric and coverage guards."""
    result: dict[str, Any] = {
        k: data[k] for k in ("gate", "status", "eligible", "paired")
    }
    if result["gate"] not in _VALID_GATES:
        raise ValueError(f"invalid gate: {result['gate']!r}")
    if result["status"] not in _VALID_STATUSES:
        raise ValueError(f"invalid status: {result['status']!r}")
    if (
        type(result["eligible"]) is not int
        or type(result["paired"]) is not int
        or not 0 <= result["paired"] <= result["eligible"]
    ):
        raise ValueError("bad coverage")
    if result["status"] == "pass" and (
        result["paired"] != result["eligible"] or not result["eligible"]
    ):
        raise ValueError("missing pairs")
    for field in sorted(_PUBLIC_EXTRA_FIELDS):
        if field not in data:
            continue
        val = data[field]
        if field == "verdict":
            if val not in _VALID_VERDICTS:
                raise ValueError(f"invalid verdict: {val!r}")
            result[field] = val
        elif field == "interval":
            if val not in _VALID_INTERVALS:
                raise ValueError(f"invalid interval: {val!r}")
            result[field] = val
        elif field == "unlocks_continuous":
            if type(val) is not bool:
                raise ValueError("unlocks_continuous must be bool")
            result[field] = val
        elif field in _NUMERIC_EXTRA_FIELDS:
            if type(val) not in (int, float) or not isfinite(val):
                raise ValueError(f"invalid numeric field: {field}")
            result[field] = val
        else:
            result[field] = _check_finite_or_safe(val)
    return result


def _read_ledger_readonly(db_path: Path) -> list[dict[str, Any]]:
    if not db_path.is_file():
        raise FileNotFoundError("missing ledger.sqlite")
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        rows = conn.execute(
            "SELECT rowid, k, s, v FROM log ORDER BY rowid ASC"
        ).fetchall()
    finally:
        conn.close()
    return [
        {"rowid": rid, "key": json.loads(k), "state": s, "payload": json.loads(v)}
        for rid, k, s, v in rows
    ]


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def replay(root: Path, *, write_outputs: bool = True) -> tuple[int, dict[str, Any]]:
    """Recompute decisions strictly from sealed run artifacts without ever reading books/."""
    run_root = Path(root)
    if not run_root.is_dir():
        return 3, {"status": "blocked", "reason": "missing_run_root"}
    try:
        freeze_data = read_json(run_root / "freeze.json")
        stored_fp = freeze_data.get("freeze_digest")
        unsigned_freeze = {k: v for k, v in freeze_data.items() if k != "freeze_digest"}
        if not stored_fp or digest(unsigned_freeze) != stored_fp:
            return 3, {"status": "blocked", "reason": "freeze_digest_mismatch"}

        ledger_rows = _read_ledger_readonly(run_root / "ledger.sqlite")
        if not ledger_rows:
            return 3, {"status": "blocked", "reason": "empty_ledger"}
        # Reject dangling intents or unknown_usage in ledger (C3).
        states_by_k: dict[str, dict[str, dict[str, Any]]] = {}
        for lr in ledger_rows:
            lk = json.dumps(lr["key"], separators=(",", ":"), ensure_ascii=False)
            states_by_k.setdefault(lk, {})[lr["state"]] = lr["payload"]
        for lk_states in states_by_k.values():
            if ("intent" in lk_states and "result" not in lk_states) or (
                "result" in lk_states and lk_states["result"].get("unknown_usage")
            ):
                return 3, {"status": "blocked", "reason": "unknown_usage"}

        ratings_path = run_root / "ratings" / "resolved.json"
        if not ratings_path.is_file():
            return 3, {"status": "blocked", "reason": "missing_ratings"}
        ratings = json.loads(ratings_path.read_text(encoding="utf-8"))
        if not isinstance(ratings, list):
            return 3, {"status": "blocked", "reason": "invalid_ratings"}

        # Require sealed appendices covering all 45 main (book, cid) keys without conflicts (C3).
        source_digests: dict[tuple[str, int], str] = {}
        app_dir = run_root / "appendices"
        app_files = sorted(app_dir.glob("*.json")) if app_dir.is_dir() else []
        if not app_files:
            return 3, {"status": "blocked", "reason": "missing_appendices"}
        for app_file in app_files:
            app = read_json(app_file)
            app_d = app.get("appendix_digest")
            app_unsigned = {k: v for k, v in app.items() if k != "appendix_digest"}
            if not app_d or digest(app_unsigned) != app_d:
                return 3, {
                    "status": "blocked",
                    "reason": "appendix_digest_mismatch",
                }
            for bk_ch, sh in (app.get("source_hashes") or {}).items():
                if ":" in bk_ch:
                    book, ch_s = bk_ch.rsplit(":", 1)
                    key = (book, int(ch_s))
                    if key in source_digests and source_digests[key] != str(sh):
                        return 3, {
                            "status": "blocked",
                            "reason": "appendix_source_hash_conflict",
                        }
                    source_digests[key] = str(sh)

        main_blocks = tuple(b for b in BLOCKS if b.phase == "main")
        required_keys = {(b.book, cid) for b in main_blocks for cid in b.ids}
        if not required_keys.issubset(source_digests.keys()):
            return 3, {"status": "blocked", "reason": "incomplete_appendices"}

        lineage_rows = _load_jsonl(run_root / "lineage.jsonl")
        if not lineage_rows:
            return 3, {"status": "blocked", "reason": "missing_lineage"}
        if any(
            not all(f in lr for f in REQUIRED_LINEAGE_FIELDS) for lr in lineage_rows
        ):
            return 3, {"status": "blocked", "reason": "invalid_lineage_schema"}

        machine = str(freeze_data.get("machine") or "windows")
        has_h = any(r.get("stage") == "H" for r in ratings)

        table_l = build_paired_table(
            [r for r in ratings if r.get("stage") == "L"],
            main_blocks,
            source_digests,
            machine=machine,
            freeze=stored_fp,
            require_final=False,
        )
        sum_l = summarize_main_pairs(table_l)
        gate2 = evaluate_gate2_local(
            sum_l,
            eligible=45,
            paired=sum_l.get("prose_count", 0) + sum_l.get("note_count", 0)
            if sum_l.get("status") == "ok"
            else 0,
        )

        metrics_payload: dict[str, Any] = {
            "freeze_digest": stored_fp,
            "machine": machine,
            "gate2": {
                "status": gate2["status"],
                "interval": gate2["interval"],
                "reasons": gate2["reasons"],
                "summary": sum_l,
            },
        }
        decision_payload: dict[str, Any] = {
            "freeze_digest": stored_fp,
            "machine": machine,
            "gate2": gate2,
        }

        if has_h:
            table_full = build_paired_table(
                ratings,
                main_blocks,
                source_digests,
                machine=machine,
                freeze=stored_fp,
                require_final=True,
            )
            sum_full = summarize_main_pairs(table_full)
            op_inputs_path = run_root / "operational_inputs.json"
            if not op_inputs_path.is_file():
                return 3, {"status": "blocked", "reason": "missing_operational_inputs"}
            op_inputs = dict(read_json(op_inputs_path))
            t_h_qa_failures = int(op_inputs.pop("t_h_qa_failures", 0))
            op_res = evaluate_operational_gate(**op_inputs)

            # Derive H-of-T bracket, note, and route-switch checks directly from ratings/lineage (C2).
            t_h_bracket_failures = sum(
                1
                for r in ratings
                if r.get("stage") == "H"
                and r.get("branch") == "T"
                and r.get("label") == "prose"
                and r.get("brackets_ok") is False
            )
            t_h_note_failures = sum(
                1
                for r in ratings
                if r.get("stage") == "H"
                and r.get("branch") == "T"
                and r.get("label") == "author_note"
                and r.get("note_passed") is False
            )
            route_switched = any(
                lr.get("branch") == "T" and lr.get("origin") == "locked_agy"
                for lr in lineage_rows
            )
            gate3 = evaluate_gate3_hybrid(
                sum_full,
                operational_result=op_res,
                t_h_note_failures=t_h_note_failures,
                t_h_qa_failures=t_h_qa_failures,
                t_h_bracket_failures=t_h_bracket_failures,
                route_switched_to_agy=route_switched,
            )
            metrics_payload["gate3"] = {"summary": sum_full, "operational": op_res}
            decision_payload["gate3"] = gate3

            pub = public_summary(
                {
                    "gate": "hybrid45",
                    "status": gate3["status"],
                    "eligible": 45,
                    "paired": (
                        sum_full.get("prose_count", 0) + sum_full.get("note_count", 0)
                        if sum_full.get("status") == "ok"
                        else 0
                    ),
                    "verdict": gate3["verdict"],
                    "unlocks_continuous": gate3["unlocks_continuous"],
                }
            )
        else:
            pub = public_summary(
                {
                    "gate": "local45",
                    "status": gate2["status"],
                    "eligible": 45,
                    "paired": (
                        sum_l.get("prose_count", 0) + sum_l.get("note_count", 0)
                        if sum_l.get("status") == "ok"
                        else 0
                    ),
                    "interval": gate2["interval"],
                }
            )

        recomputed_metrics_digest = digest(metrics_payload)
        decision_payload["ratings_digest"] = digest(ratings)
        decision_payload["metrics_digest"] = recomputed_metrics_digest
        recomputed_digest = digest(decision_payload)
        decision_payload["decision_digest"] = recomputed_digest
        pub["decision_digest"] = recomputed_digest

        # Verify existing decision.json & metrics.json; in read-only mode require both (C3).
        existing_dec_path = run_root / "decision.json"
        existing_metrics_path = run_root / "metrics.json"
        if not write_outputs and (
            not existing_dec_path.is_file() or not existing_metrics_path.is_file()
        ):
            return 3, {"status": "blocked", "reason": "missing_stored_report"}
        if existing_metrics_path.is_file():
            existing_metrics = read_json(existing_metrics_path)
            if digest(existing_metrics) != recomputed_metrics_digest:
                return 3, {"status": "blocked", "reason": "metrics_digest_mismatch"}
        if existing_dec_path.is_file():
            existing_dec = read_json(existing_dec_path)
            if existing_dec.get("decision_digest") != recomputed_digest:
                return 3, {"status": "blocked", "reason": "decision_digest_mismatch"}

        if write_outputs:
            atomic_write_text(
                existing_metrics_path,
                json.dumps(metrics_payload, indent=2, sort_keys=True, allow_nan=False),
            )
            atomic_write_text(
                existing_dec_path,
                json.dumps(decision_payload, indent=2, sort_keys=True, allow_nan=False),
            )

        return 0, pub
    except (
        PermissionError,
        ValueError,
        TypeError,
        FileNotFoundError,
        sqlite3.Error,
    ) as exc:
        return 3, {"status": "blocked", "reason": type(exc).__name__}
