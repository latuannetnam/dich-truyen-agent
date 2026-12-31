"""Pre-QA (H0) vs post-QA (H) evidence verification, rescue union, and lineage store."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars
from dich_truyen_agent.storage import atomic_write_text

REQUIRED_LINEAGE_FIELDS: tuple[str, ...] = (
    "machine",
    "phase",
    "block",
    "book",
    "chapter",
    "branch",
    "stage",
    "content_hash",
    "source_hash",
    "seed",
    "glossary_hash",
    "tail_hash",
    "origin",
    "event_ids",
    "check_status",
)


def _normalize_lf_bytes(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def read_pair(
    snapshot: Path,
    final: Path,
    promoted: str | None,
    audited: str | None,
) -> tuple[bytes, bytes]:
    """Read raw H0 snapshot and H final bytes strictly verifying both SHA-256 digests."""
    if not snapshot.is_file() or not final.is_file():
        raise ValueError("missing evidence")
    before, after = snapshot.read_bytes(), final.read_bytes()
    if (sha256(before).hexdigest(), sha256(after).hexdigest()) != (promoted, audited):
        raise ValueError("QA evidence mismatch")
    return before, after


def read_pair_lf(
    snapshot: Path,
    final: Path,
    promoted: str | None,
    audited: str | None,
) -> tuple[str, str]:
    """Read H0/H texts using LF normalization to match streaming_qa snapshot storage."""
    if not snapshot.is_file() or not final.is_file():
        raise ValueError("missing evidence")
    before_bytes = _normalize_lf_bytes(snapshot.read_bytes())
    after_bytes = _normalize_lf_bytes(final.read_bytes())
    if (sha256(before_bytes).hexdigest(), sha256(after_bytes).hexdigest()) != (
        promoted,
        audited,
    ):
        raise ValueError("QA evidence mismatch")
    return before_bytes.decode("utf-8"), after_bytes.decode("utf-8")


def save_pre_qa_snapshot_once(snapshot_path: Path, text: str) -> str:
    """Save pre-QA snapshot once; refuse to overwrite with differing content on resume."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    digest = sha256(normalized.encode("utf-8")).hexdigest()
    if snapshot_path.is_file():
        existing = _normalize_lf_bytes(snapshot_path.read_bytes())
        if sha256(existing).hexdigest() != digest:
            raise ValueError(
                f"pre-QA snapshot overwrite rejected: {snapshot_path.name}"
            )
        return digest
    atomic_write_text(snapshot_path, normalized)
    return digest


def collect_hybrid_evidence(
    branch_ws: Path,
    run_id: str,
    chapter_id: int,
    final_path: Path,
    *,
    observer_snapshot_path: Path | None = None,
    qa_exempt: bool = False,
) -> dict[str, Any]:
    """Verify H0 and H after finish_and_drain without falling back to H for missing H0."""
    prov_path = Path(branch_ws) / "reports" / "easy-provenance.json"
    if not prov_path.is_file():
        raise ValueError("missing easy-provenance.json")
    prov = json.loads(prov_path.read_text(encoding="utf-8"))
    entry = prov.get(str(int(chapter_id)))
    if not isinstance(entry, dict):
        raise ValueError(f"missing provenance entry for chapter {chapter_id}")

    promoted_sha = entry.get("promoted_sha256")
    audited_sha = entry.get("qa_audited_sha256")
    is_note = bool(entry.get("is_note"))
    snap_path = (
        Path(branch_ws)
        / "reports"
        / "runs"
        / run_id
        / "pre_qa_snapshots"
        / f"ch-{int(chapter_id):04d}.txt"
    )
    if not snap_path.is_file() and observer_snapshot_path is not None:
        snap_path = Path(observer_snapshot_path)

    # For QA-exempt notes/chapters, allow H0==H ONLY with verified before==after hash and explicit exemption.
    if not audited_sha:
        if (is_note or qa_exempt) and snap_path.is_file() and final_path.is_file():
            before_text, after_text = read_pair_lf(
                snap_path, final_path, promoted_sha, promoted_sha
            )
            return {
                "chapter_id": int(chapter_id),
                "h0_text": before_text,
                "h_text": after_text,
                "promoted_sha256": promoted_sha,
                "qa_audited_sha256": promoted_sha,
                "changed_by_qa": False,
                "qa_exempt": True,
                "is_note": is_note,
            }
        raise ValueError(f"missing qa_audited_sha256 for chapter {chapter_id}")

    before_text, after_text = read_pair_lf(
        snap_path, final_path, promoted_sha, audited_sha
    )
    return {
        "chapter_id": int(chapter_id),
        "h0_text": before_text,
        "h_text": after_text,
        "promoted_sha256": promoted_sha,
        "qa_audited_sha256": audited_sha,
        "changed_by_qa": promoted_sha != audited_sha,
        "qa_exempt": False,
        "is_note": is_note,
    }


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Return sorted non-overlapping union of half-open intervals [lo, hi)."""
    valid = sorted((int(lo), int(hi)) for lo, hi in intervals if int(hi) > int(lo))
    if not valid:
        return []
    merged: list[tuple[int, int]] = [valid[0]]
    for lo, hi in valid[1:]:
        prev_lo, prev_hi = merged[-1]
        if lo <= prev_hi:
            merged[-1] = (prev_lo, max(prev_hi, hi))
        else:
            merged.append((lo, hi))
    return merged


def rescued_cjk_union(raw_text: str, rescued_spans: list[tuple[int, int]]) -> int:
    """Count unique CJK chars covered by rescued source offsets (never double-counts overlaps)."""
    merged = merge_intervals(rescued_spans)
    total = 0
    for lo, hi in merged:
        lo_c = max(0, lo)
        hi_c = min(len(raw_text), hi)
        if hi_c > lo_c:
            total += count_cjk_chars(raw_text[lo_c:hi_c])
    return total


def store_artifact(run_root: Path, text: str) -> str:
    """Persist content-addressed UTF-8 LF artifact under <run_root>/artifacts/."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    digest = sha256(normalized.encode("utf-8")).hexdigest()
    dest = Path(run_root) / "artifacts" / f"{digest}.txt"
    if not dest.is_file():
        atomic_write_text(dest, normalized)
    return digest


def append_lineage(run_root: Path, record: dict[str, Any]) -> None:
    """Validate required fields and append one JSONL lineage record."""
    missing = [k for k in REQUIRED_LINEAGE_FIELDS if k not in record]
    if missing:
        raise ValueError(f"lineage record missing fields: {', '.join(missing)}")
    lineage_path = Path(run_root) / "lineage.jsonl"
    lineage_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, sort_keys=True, allow_nan=False, ensure_ascii=False)
    with lineage_path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(line + "\n")
