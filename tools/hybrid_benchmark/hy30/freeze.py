"""Round-by-round freeze fingerprints and tamper-evident receipt checks for hy30."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from dich_truyen_agent.storage import atomic_write_text

GATE_CHAIN: dict[str, str | None] = {
    "smoke": None,
    "dev": "smoke",
    "pilot": "dev",
    "local45": "pilot",
    "hybrid45": "local45",
    "continuous": "hybrid45",
}

REQUIRED_MAIN_FREEZE_FIELDS: tuple[str, ...] = (
    "head",
    "manifest",
    "models",
    "template",
    "tokenizer",
    "sampler",
    "slot",
    "runtime",
    "machine",
    "seed",
    "grader",
    "policy",
    "budget",
    "rubric",
    "candidate_digest",
    "pilot_receipt_digest",
)


def digest(value: Any) -> str:
    """Compute canonical SHA-256 hex digest for JSON-serializable metadata."""
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode("utf-8")).hexdigest()


def require_receipt(receipt: dict[str, Any], previous: str, fingerprint: str) -> None:
    """Require exact gate name, freeze fingerprint, and status='pass'."""
    if (receipt.get("gate"), receipt.get("freeze"), receipt.get("status")) != (
        previous,
        fingerprint,
        "pass",
    ):
        raise PermissionError("gate closed")


def write_immutable_json(path: Path, data: dict[str, Any]) -> str:
    """Atomically write JSON once; accept an existing file only if its digest matches."""
    target = Path(path)
    expected = digest(data)
    if target.is_file():
        existing = json.loads(target.read_text(encoding="utf-8"))
        if digest(existing) != expected:
            raise ValueError(f"immutable artifact conflict: {target.name}")
        return expected
    atomic_write_text(
        target,
        json.dumps(data, indent=2, sort_keys=True, allow_nan=False, ensure_ascii=False),
    )
    return expected


def read_json(path: Path) -> dict[str, Any]:
    target = Path(path)
    if not target.is_file():
        raise PermissionError(f"missing frozen artifact: {target.name}")
    loaded = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"invalid JSON object in {target.name}")
    return loaded


def build_main_freeze(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate required fields and return a main freeze object with its digest."""
    missing = [
        k for k in REQUIRED_MAIN_FREEZE_FIELDS if k not in payload or payload[k] is None
    ]
    if missing:
        raise ValueError(f"incomplete main freeze; missing: {', '.join(missing)}")
    body = {k: payload[k] for k in sorted(payload) if k != "freeze_digest"}
    return {**body, "freeze_digest": digest(body)}


def build_mac_child_fingerprint(
    parent_freeze_digest: str,
    *,
    machine: str,
    blocks: list[dict[str, Any]],
    file_hashes: dict[str, str],
    sampler: dict[str, Any],
    slot: int,
    runtime: dict[str, Any],
) -> dict[str, Any]:
    """Construct a child fingerprint for Mac verification that cannot unlock Windows 40."""
    if machine != "mac":
        raise ValueError("child fingerprint requires machine='mac'")
    body = {
        "kind": "mac_child",
        "parent_freeze_digest": str(parent_freeze_digest),
        "machine": machine,
        "blocks": blocks,
        "file_hashes": file_hashes,
        "sampler": sampler,
        "slot": int(slot),
        "runtime": runtime,
        "unlocks_windows_continuous": False,
    }
    return {**body, "child_digest": digest(body)}


def write_receipt(
    run_root: Path,
    *,
    gate: str,
    run_id: str,
    machine: str,
    freeze_fp: str,
    status: str,
    evidence: dict[str, Any],
    previous_receipt_digest: str | None = None,
    interval: str | None = None,
) -> dict[str, Any]:
    """Persist a tamper-evident gate receipt under <run_root>/receipts/<gate>.json."""
    if gate not in GATE_CHAIN and gate != "mac10":
        raise ValueError(f"unknown gate: {gate!r}")
    ev_digest = digest(evidence)
    receipt: dict[str, Any] = {
        "gate": gate,
        "run_id": str(run_id),
        "machine": str(machine),
        "freeze": str(freeze_fp),
        "status": str(status),
        "evidence_digest": ev_digest,
        "previous_receipt_digest": previous_receipt_digest,
    }
    if interval is not None:
        receipt["interval"] = str(interval)
    receipt["receipt_digest"] = digest(receipt)
    write_immutable_json(Path(run_root) / "receipts" / f"{gate}.json", receipt)
    return receipt


def load_and_verify_receipt(
    run_root: Path,
    gate: str,
    *,
    expected_run_id: str,
    expected_machine: str,
    expected_freeze: str,
    evidence: dict[str, Any],
    require_pass: bool = True,
    expected_prev_digest: str | None = None,
    expected_head: str | None = None,
    current_head: str | None = None,
) -> dict[str, Any]:
    """Read receipt from <run_root>/receipts/<gate>.json and recompute all digests."""
    if (
        expected_head is not None
        and current_head is not None
        and expected_head != current_head
    ):
        raise PermissionError("HEAD drift")
    receipt = read_json(Path(run_root) / "receipts" / f"{gate}.json")
    stored_rd = receipt.get("receipt_digest")
    unsigned = {k: v for k, v in receipt.items() if k != "receipt_digest"}
    if not stored_rd or digest(unsigned) != stored_rd:
        raise PermissionError("receipt digest mismatch")
    if receipt.get("run_id") != expected_run_id:
        raise PermissionError("run ID mismatch")
    if receipt.get("machine") != expected_machine:
        raise PermissionError("machine mismatch")
    if digest(evidence) != receipt.get("evidence_digest"):
        raise PermissionError("evidence digest mismatch")
    if (
        expected_prev_digest is not None
        and receipt.get("previous_receipt_digest") != expected_prev_digest
    ):
        raise PermissionError("previous receipt chain mismatch")
    if require_pass:
        require_receipt(receipt, gate, expected_freeze)
    elif (receipt.get("gate"), receipt.get("freeze")) != (gate, expected_freeze):
        raise PermissionError("gate closed")
    return receipt


def authorize_continuous_windows(
    run_root: Path,
    *,
    run_id: str,
    machine: str,
    freeze_fp: str,
    local45_evidence: dict[str, Any],
    hybrid45_evidence: dict[str, Any],
    expected_head: str,
    current_head: str,
) -> None:
    """Verify full Windows chain local45 -> hybrid45 (with final interval resolved) before 40."""
    if machine != "windows":
        raise PermissionError("only Windows main receipt can unlock continuous 40")
    local_rec = load_and_verify_receipt(
        run_root,
        "local45",
        expected_run_id=run_id,
        expected_machine="windows",
        expected_freeze=freeze_fp,
        evidence=local45_evidence,
        expected_head=expected_head,
        current_head=current_head,
    )
    hyb_rec = load_and_verify_receipt(
        run_root,
        "hybrid45",
        expected_run_id=run_id,
        expected_machine="windows",
        expected_freeze=freeze_fp,
        evidence=hybrid45_evidence,
        expected_prev_digest=local_rec["receipt_digest"],
        expected_head=expected_head,
        current_head=current_head,
    )
    if hyb_rec.get("interval") not in {"equivalent", "noninferior"}:
        raise PermissionError(
            "continuous 40 requires resolved equivalent/noninferior interval"
        )


def seal_appendix(
    run_root: Path,
    name: str,
    *,
    phase: str,
    source_hashes: dict[str, str],
    labels: dict[str, str],
) -> dict[str, Any]:
    """Seal per-phase source hashes and prose/note labels before generation starts."""
    payload = {
        "phase": str(phase),
        "source_hashes": dict(sorted(source_hashes.items())),
        "labels": dict(sorted(labels.items())),
    }
    sealed = {**payload, "appendix_digest": digest(payload)}
    write_immutable_json(Path(run_root) / "appendices" / f"{name}.json", sealed)
    return sealed
