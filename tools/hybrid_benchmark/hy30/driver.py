"""Driver orchestrating G/T/A arms, stage gating, resume, and Mac parent manifest export."""

from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
from random import Random
from typing import Any

from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
from dich_truyen_agent.storage import atomic_write_text

from .freeze import (
    GATE_CHAIN,
    authorize_continuous_windows,
    digest,
    load_and_verify_receipt,
    read_json,
    write_immutable_json,
)
from .ledger import Ledger, make_key
from .paired import summarize_continuous_40
from .suite import BLOCKS, Block, manifest_records
from .workspace import DEFAULT_BENCH_BASE

MAC_BLOCKS: tuple[tuple[str, int, int], ...] = (
    ("gou-zai-chu-sheng-mo-men-dang-ren-cai", 745, 749),
    ("kiem-lai", 881, 885),
)


def arm(branch: str, local: bool) -> dict[str, Any]:
    """Return explicit OrchestratorConfig kwargs for arm A, G, or T."""
    if branch not in ("G", "T", "A") or (branch == "A" and local):
        raise ValueError("invalid arm")
    common: dict[str, Any] = {
        "start_at": "translate",
        "seed_chapters": 0,
        "quota_auto_wait_5h": False,
        "llama_autostart": False,
        "auto_approve": True,
    }
    if branch == "A":
        return {
            **common,
            "engine": "agy",
            "requested_engine": "agy",
            "effective_engine": "agy",
            "hybrid_quality_profile": "legacy",
            "hybrid_quality_revision": "legacy-v2112",
            "qa_mode": None,
            "qa_repair": "report",
            "stop_after": "translate",
        }
    return {
        **common,
        "engine": "hybrid",
        "requested_engine": "hybrid",
        "effective_engine": "hybrid",
        "hybrid_quality_profile": "easy",
        "hybrid_quality_revision": "easy-v2",
        "hybrid_glossary_mode": "off" if local else "local",
        "hybrid_max_local_cjk": 0,
        "qa_mode": "selective",
        "qa_repair": "auto",
        "stop_after": "translate" if local else "qa",
    }


def execute(
    branch: str,
    local: bool,
    *,
    factory: Any,
    observer: Any,
    settings: dict[str, Any],
    runner: Any = None,
    resume: bool = False,
) -> Any:
    """Start or resume one branch through BookOrchestrator with explicit factory binding."""
    if (factory is None) != (branch == "A"):
        raise ValueError("unexpected factory")
    config = OrchestratorConfig(**arm(branch, local), **settings)
    orchestrator = BookOrchestrator(
        runner=runner,
        hybrid_factory=factory,
        hybrid_observer=observer,
    )
    if resume:
        return orchestrator.resume(config.workspace_root)
    return orchestrator.start(config)


def read_hy30_gguf() -> Path:
    """Read HY30_GGUF from environment only when a live T model is required."""
    raw = (os.environ.get("HY30_GGUF") or "").strip()
    if not raw:
        raise RuntimeError("HY30_GGUF environment variable is not set")
    return Path(raw)


def block_branch_order(block_index: int, seed: int) -> tuple[str, str]:
    """Deterministically pick initial G/T order from seed and alternate on subsequent blocks."""
    first_is_g = Random(seed).randrange(2) == 0
    if block_index % 2 == 1:
        first_is_g = not first_is_g
    return ("G", "T") if first_is_g else ("T", "G")


def strict_label_source(parsed: Any) -> str:
    """Validate isolated source-labeling output without guessing prose on malformed schema."""
    if not isinstance(parsed, dict) or set(parsed.keys()) != {"label"}:
        raise ValueError("invalid source label schema")
    label = parsed["label"]
    if label not in ("prose", "author_note"):
        raise ValueError(f"invalid source label value: {label!r}")
    return str(label)


def export_mac_parent_manifest(
    run_root: Path,
    *,
    parent_freeze_digest: str,
    file_hashes: dict[str, str],
    sampler: dict[str, Any],
) -> Path:
    """Export allowlisted mac-transfer/parent.json without Windows paths or chapter contents."""
    allowed_blocks = [
        {
            "book": b.book,
            "start": b.start,
            "end": b.end,
            "predecessor": b.predecessor,
            "snapshot": b.snapshot,
        }
        for b in BLOCKS
        if (b.book, b.start, b.end) in MAC_BLOCKS
    ]
    payload = {
        "schema": "hy30-mac-parent-v1",
        "parent_freeze_digest": str(parent_freeze_digest),
        "blocks": allowed_blocks,
        "file_hashes": dict(sorted(file_hashes.items())),
        "sampler": sampler,
        "unlocks_windows_continuous": False,
    }
    out = Path(run_root) / "mac-transfer" / "parent.json"
    write_immutable_json(out, payload)
    return out


def _check_qa_pause_state(outcome: dict[str, Any]) -> dict[str, Any]:
    """Never auto-approve pending QA warnings; report approval_required explicitly."""
    if (
        outcome.get("status") == "paused"
        and outcome.get("pending_approval") == "qa_approval"
    ):
        return {
            "status": "paused",
            "reason": "qa_approval_pending",
            "auto_approved": False,
        }
    return outcome


def run_block_three_branches(
    *,
    run_id: str,
    machine: str,
    phase: str,
    block: Block,
    local: bool,
    seed: int,
    ledger: Ledger,
    branch_exec: Callable[[str, Block, int], dict[str, Any]],
    block_index: int = 0,
) -> dict[str, Any]:
    """Run G, T (in alternating seeded order), and A (hybrid only) with ledger idempotency."""
    order: list[str] = list(block_branch_order(block_index, seed))
    if not local:
        order.append("A")

    existing = ledger.states_by_key()
    results: dict[str, Any] = {}
    halted = False
    for branch in order:
        prefix = [
            run_id,
            machine,
            phase,
            block.key,
            branch,
            block.start,
            "block",
            "run",
        ]
        matching_attempts: list[tuple[int, dict[str, dict[str, Any]]]] = []
        for raw_key, states in existing.items():
            try:
                parsed_key = json.loads(raw_key)
            except (TypeError, ValueError):
                continue
            if (
                isinstance(parsed_key, list)
                and len(parsed_key) == 9
                and parsed_key[:8] == prefix
            ):
                matching_attempts.append((int(parsed_key[8]), states))
        succeeded = next(
            (
                states["result"]
                for _att, states in sorted(matching_attempts)
                if "result" in states and states["result"].get("status") == "ok"
            ),
            None,
        )
        if succeeded is not None:
            # Resume must never re-run already completed branches (especially A).
            results[branch] = succeeded
            continue
        # Block blind retry when any prior attempt has dangling intent or unknown_usage (I9).
        has_unknown = any(
            ("intent" in states and "result" not in states)
            or ("result" in states and bool(states["result"].get("unknown_usage")))
            for _att, states in matching_attempts
        )
        if has_unknown:
            halted = True
            results[branch] = {
                "status": "blocked",
                "reason": "unknown_usage",
                "unknown_usage": True,
            }
            break
        attempt = max((att for att, _s in matching_attempts), default=0) + 1
        key = make_key(
            run_id,
            machine,
            phase,
            block.key,
            branch,
            block.start,
            "block",
            "run",
            attempt,
        )
        ledger.record(
            key, "intent", {"block": block.key, "branch": branch, "local": local}
        )
        out = _check_qa_pause_state(branch_exec(branch, block, seed))
        results[branch] = out
        if out.get("status") == "ok":
            ledger.record(key, "result", out)
        else:
            halted = True
            ledger.record(
                key,
                "result",
                {
                    "status": out.get("status", "incomplete"),
                    "failed_chapter": out.get("failed_chapter"),
                    "reason": out.get("reason", "branch_failed"),
                    "unknown_usage": bool(out.get("unknown_usage", False)),
                },
            )
            # Halt on local failure or any quota/approval pause without spending cloud on A (I9).
            if local or out.get("status") in {"paused", "quota_wait_5h"}:
                break
    return {
        "block": block.key,
        "status": "incomplete" if halted else "ok",
        "branches": results,
    }


def run_continuous_40_simulation(
    *,
    block: Block,
    chapter_eval: Callable[[int], dict[str, Any]],
) -> dict[str, Any]:
    """Run a 40-chapter sequence continuously and surface milestones 1019 and 1039."""
    if block.phase != "continuous" or block.size != 40:
        raise ValueError("expected 40-chapter continuous block")
    entries: list[dict[str, Any]] = []
    for cid in block.ids:
        entries.append(chapter_eval(cid))
    return summarize_continuous_40(entries)


def _validate_mac_parent_schema(parent: dict[str, Any]) -> None:
    if not parent.get("parent_freeze_digest"):
        raise ValueError("invalid_mac_parent_manifest")
    if parent.get("unlocks_windows_continuous") is not False:
        raise ValueError("invalid_mac_parent_manifest")
    if not isinstance(parent.get("file_hashes"), dict) or not isinstance(
        parent.get("sampler"), dict
    ):
        raise ValueError("invalid_mac_parent_manifest")
    blocks = parent.get("blocks")
    if not isinstance(blocks, list) or len(blocks) != len(MAC_BLOCKS):
        raise ValueError("invalid_mac_parent_manifest")
    got = {
        (b.get("book"), b.get("start"), b.get("end"))
        for b in blocks
        if isinstance(b, dict)
    }
    if got != set(MAC_BLOCKS):
        raise ValueError("invalid_mac_parent_manifest")


def _load_verified_freeze_digest(root: Path) -> tuple[str, dict[str, Any]]:
    freeze_path = root / "freeze.json"
    if not freeze_path.is_file():
        raise PermissionError("missing_freeze")
    data = read_json(freeze_path)
    fp = data.get("freeze_digest")
    unsigned = {k: v for k, v in data.items() if k != "freeze_digest"}
    if not fp or digest(unsigned) != fp:
        raise PermissionError("freeze_digest_mismatch")
    return str(fp), data


def run_stage(
    args: Any,
    *,
    run_root: Path | None = None,
    stage_handler: Callable[[str, Path], tuple[int, dict[str, Any]]] | None = None,
    evidence_by_gate: dict[str, dict[str, Any]] | None = None,
    current_head: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Enforce verified freeze & receipt prerequisites before opening any slice (C1)."""
    root = run_root if run_root is not None else (DEFAULT_BENCH_BASE / args.run)
    machine = getattr(args, "machine", "windows")
    stage = args.stage

    if stage == "mac10":
        if machine != "mac":
            return 3, {"status": "blocked", "reason": "mac10_requires_mac_machine"}
        parent_path = root / "mac-transfer" / "parent.json"
        if not parent_path.is_file():
            return 3, {"status": "blocked", "reason": "missing_mac_parent_manifest"}
        try:
            _validate_mac_parent_schema(read_json(parent_path))
        except ValueError:
            return 3, {"status": "blocked", "reason": "invalid_mac_parent_manifest"}
    else:
        if machine != "windows":
            return 3, {"status": "blocked", "reason": "windows_stage_on_mac"}
        prev_gate = GATE_CHAIN.get(stage)
        if prev_gate is not None:
            rec_path = root / "receipts" / f"{prev_gate}.json"
            if not rec_path.is_file():
                return 3, {
                    "status": "blocked",
                    "reason": f"missing_prerequisite:{prev_gate}",
                }
            try:
                fp, freeze_data = _load_verified_freeze_digest(root)
                ev_map = evidence_by_gate or {}
                if stage == "continuous":
                    if "local45" not in ev_map or "hybrid45" not in ev_map:
                        return 3, {
                            "status": "blocked",
                            "reason": "missing_prerequisite_evidence",
                        }
                    authorize_continuous_windows(
                        root,
                        run_id=args.run,
                        machine="windows",
                        freeze_fp=fp,
                        local45_evidence=ev_map["local45"],
                        hybrid45_evidence=ev_map["hybrid45"],
                        expected_head=str(freeze_data.get("head") or ""),
                        current_head=str(
                            current_head
                            if current_head is not None
                            else freeze_data.get("head") or ""
                        ),
                    )
                else:
                    if prev_gate not in ev_map:
                        return 3, {
                            "status": "blocked",
                            "reason": "missing_prerequisite_evidence",
                        }
                    load_and_verify_receipt(
                        root,
                        prev_gate,
                        expected_run_id=args.run,
                        expected_machine="windows",
                        expected_freeze=fp,
                        evidence=ev_map[prev_gate],
                        expected_head=str(freeze_data.get("head") or ""),
                        current_head=current_head,
                    )
            except PermissionError as exc:
                return 3, {"status": "blocked", "reason": str(exc)}

    if getattr(args, "resume", False):
        ledger_path = root / "ledger.sqlite"
        if not ledger_path.is_file():
            return 3, {"status": "blocked", "reason": "missing_ledger_for_resume"}
        try:
            _load_verified_freeze_digest(root)
        except PermissionError as exc:
            return 3, {"status": "blocked", "reason": str(exc)}
        with Ledger(ledger_path) as led:
            rec_state = led.reconcile_resume()
            if rec_state["unknown_usage"]:
                return 3, {"status": "blocked", "reason": "unknown_usage"}

    if stage_handler is not None:
        return stage_handler(stage, root)
    return 0, {"status": "ready", "stage": stage, "machine": machine}


def _prepare_metadata(
    root: Path, run_id: str, machine: str
) -> tuple[int, dict[str, Any]]:
    if machine == "mac":
        parent_path = root / "mac-transfer" / "parent.json"
        if not parent_path.is_file():
            return 3, {"status": "blocked", "reason": "missing_mac_parent_manifest"}
        parent = read_json(parent_path)
        if not parent.get("parent_freeze_digest"):
            return 3, {"status": "blocked", "reason": "invalid_mac_parent_manifest"}
        return 0, {
            "status": "prepared",
            "run_id": run_id,
            "machine": "mac",
            "parent_freeze_digest": parent["parent_freeze_digest"],
        }
    manifest = {"run_id": run_id, "machine": machine, "blocks": manifest_records()}
    manifest["manifest_digest"] = digest(manifest)
    manifest_path = root / "manifest.json"
    if manifest_path.is_file():
        existing = read_json(manifest_path)
        if existing.get("manifest_digest") != manifest["manifest_digest"]:
            return 3, {"status": "blocked", "reason": "manifest_drift"}
    else:
        atomic_write_text(
            manifest_path,
            json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False),
        )
    return 0, {
        "status": "prepared",
        "run_id": run_id,
        "machine": machine,
        "manifest_digest": manifest["manifest_digest"],
        "sealed_reads": 0,
    }


def _status_summary(
    root: Path, run_id: str, machine: str
) -> tuple[int, dict[str, Any]]:
    receipts_dir = root / "receipts"
    gates: dict[str, str] = {}
    if receipts_dir.is_dir():
        for p in sorted(receipts_dir.glob("*.json")):
            data = json.loads(p.read_text(encoding="utf-8"))
            gates[data.get("gate", p.stem)] = str(data.get("status", "unknown"))
    return 0, {
        "status": "ok",
        "run_id": run_id,
        "machine": machine,
        "gates": gates,
    }


def _run_offline_check(run_id: str) -> tuple[int, dict[str, Any]]:
    """Run full synthetic CPU pipeline checks (hash mismatch, context overflow, receipt, quota pause)."""
    import tempfile
    from .access import check_read
    from .freeze import require_receipt
    from .spans import fits
    from .workspace import check_hash

    checks: dict[str, bool] = {}
    with tempfile.TemporaryDirectory(prefix=f"hy30-offline-{run_id}-") as tmp:
        root = Path(tmp)
        # 1. Hash mismatch rejected
        sample = root / "ch.txt"
        sample.write_bytes(b"synthetic-source")
        try:
            check_hash(sample, "0" * 64)
            checks["hash_mismatch_rejected"] = False
        except ValueError:
            checks["hash_mismatch_rejected"] = True

        # 2. Context overflow rejected
        checks["context_overflow_rejected"] = not fits(3841, 8192) and fits(3840, 8192)

        # 3. Closed receipt rejected
        try:
            require_receipt(
                {"gate": "hybrid45", "freeze": "a", "status": "uncertain"},
                "hybrid45",
                "a",
            )
            checks["closed_receipt_rejected"] = False
        except PermissionError:
            checks["closed_receipt_rejected"] = True

        # 4. Sealed continuous read denied
        try:
            check_read(BLOCKS[-1], 1000, "raw", None)
            checks["sealed_read_denied"] = False
        except PermissionError:
            checks["sealed_read_denied"] = True

        # 5. Quota pause preserved without auto-retry via fake runner + fake clock
        fake_clock = [0.0]

        def fake_branch(branch: str, _blk: Block, _seed: int) -> dict[str, Any]:
            fake_clock[0] += 1.0
            if branch == "T":
                return {"status": "paused", "reason": "quota_pause_weekly"}
            return {"status": "ok"}

        with Ledger(root / "ledger.sqlite") as led:
            paused = run_block_three_branches(
                run_id=run_id,
                machine="windows",
                phase="hybrid45",
                block=BLOCKS[2],
                local=False,
                seed=7,
                ledger=led,
                branch_exec=fake_branch,
            )
            checks["quota_pause_handled"] = (
                paused["status"] == "incomplete"
                and paused["branches"]["T"]["status"] == "paused"
            )

    offline_ok = all(checks.values())
    return (0 if offline_ok else 3), {
        "offline_ok": offline_ok,
        "run_id": run_id,
        "checks": checks,
        "gpu_started": False,
        "agy_calls": 0,
        "sealed_reads": 0,
        "source_writes": 0,
    }


def dispatch(
    args: Any,
    *,
    base_dir: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Dispatch parsed CLI commands returning (exit_code, aggregate_summary)."""
    try:
        base = Path(base_dir) if base_dir is not None else DEFAULT_BENCH_BASE
        root = base / args.run
        cmd = args.command
        machine = getattr(args, "machine", "windows")

        if cmd == "offline-check":
            return _run_offline_check(args.run)
        if cmd == "prepare":
            return _prepare_metadata(root, args.run, machine)
        if cmd == "status":
            return _status_summary(root, args.run, machine)
        if cmd == "run":
            if not getattr(args, "resume", False):
                rec_path = root / "receipts" / f"{args.stage}.json"
                if rec_path.is_file():
                    rec = read_json(rec_path)
                    stored_rd = rec.get("receipt_digest")
                    unsigned_r = {k: v for k, v in rec.items() if k != "receipt_digest"}
                    if (
                        stored_rd
                        and digest(unsigned_r) == stored_rd
                        and rec.get("status") == "pass"
                    ):
                        return 3, {
                            "status": "blocked",
                            "reason": "stage_already_completed",
                        }
                    return 3, {
                        "status": "blocked",
                        "reason": "existing_receipt_invalid",
                    }
            if args.stage == "smoke":
                from .smoke import run_smoke

                return run_stage(
                    args,
                    run_root=root,
                    stage_handler=lambda _, path: run_smoke(
                        path, args.run, read_hy30_gguf()
                    ),
                )
            if args.stage in {"dev", "pilot"} and machine == "windows":
                from .t20 import run_t20

                return run_t20(root, args.run, args.stage, read_hy30_gguf())
            return run_stage(
                args,
                run_root=root,
                stage_handler=lambda stage, _: (
                    3,
                    {
                        "status": "blocked",
                        "reason": "live_handler_unavailable",
                        "stage": stage,
                    },
                ),
            )
        if cmd in ("replay", "report"):
            try:
                from . import report
            except ImportError:
                return 3, {"status": "blocked", "reason": "report_module_unavailable"}
            return report.replay(root, write_outputs=(cmd == "report"))
        return 3, {"status": "blocked", "reason": "unknown_command"}
    except PermissionError:
        return 3, {"status": "blocked", "reason": "permission_denied"}
    except (ValueError, FileNotFoundError) as exc:
        return 3, {"status": "blocked", "reason": type(exc).__name__}
    except Exception as exc:
        return 1, {"status": "error", "reason": type(exc).__name__}
