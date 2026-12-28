"""Reproducible CPU-only difficulty calibration excluding all holdout & v2.12 slices."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

import yaml

from dich_truyen_agent.orchestrator.calibration import (
    DEFAULT_MODEL_FINGERPRINT,
    canonical_calibration_digest,
)
from dich_truyen_agent.orchestrator.difficulty import (
    GROUP_WEIGHTS,
    classify,
    fit_anchors,
    leave_one_quartile_out,
)
from dich_truyen_agent.orchestrator.difficulty_features import (
    FEATURE_VERSION,
    extract_windows,
    read_allowed_chapters,
)
from tools.hybrid_benchmark.v2120.manifest import (
    CROSS_BOOKS,
    GOU_ZAI,
    KIEM_LAI,
    authorize_read,
    excluded_chapters_for_book,
)


def _load_anchor_windows(
    books_dir: Path, slug: str
) -> tuple[list[dict[str, Any]], int, int]:
    bdir = Path(books_dir) / slug
    if not bdir.is_dir():
        raise ValueError(f"anchor book directory missing: {slug}")
    cat_raw = yaml.safe_load((bdir / "chapters.yaml").read_text(encoding="utf-8")) or {}
    st_raw = yaml.safe_load((bdir / "state.yaml").read_text(encoding="utf-8")) or {}
    cat_by_id = {int(e["chapter_id"]): e for e in (cat_raw.get("chapters") or [])}
    st_by_id = {int(e["chapter_id"]): e for e in (st_raw.get("chapters") or [])}
    all_ids = sorted(cat_by_id)
    excluded = excluded_chapters_for_book(slug)

    def _reader(cid: int) -> tuple[str, str]:
        if slug in CROSS_BOOKS:
            raise PermissionError(f"cross book forbidden during calibration: {slug}")
        if not authorize_read(slug, cid, "raw", "calibrate", {}):
            raise PermissionError(f"read denied during calibration: {slug} ch.{cid}")
        fname = str(cat_by_id[cid]["raw_filename"])
        text = (bdir / "raw" / fname).read_text(encoding="utf-8")
        expected = ((st_by_id.get(cid) or {}).get("raw") or {}).get("sha256") or ""
        actual = sha256(text.encode("utf-8")).hexdigest()
        if expected and actual != expected:
            # Allow CRLF vs LF file hash check cleanly by reading raw bytes hash
            file_bytes_sha = sha256((bdir / "raw" / fname).read_bytes()).hexdigest()
            if file_bytes_sha != expected:
                raise ValueError(f"hash mismatch for {slug} ch.{cid}")
            return text, actual
        return text, expected

    rows, dups = read_allowed_chapters(all_ids, excluded, _reader)
    windows = extract_windows(rows)
    return windows, len(excluded & set(all_ids)), dups


def _drift(classification: dict[str, Any]) -> float | None:
    qs = classification.get("quartiles") or []
    meds = [q["median"] for q in qs if q.get("median") is not None]
    if len(meds) < 2:
        return None
    return float(meds[-1]) - float(meds[0])


def calibrate(
    books: Path,
    root: Path,
    *,
    easy_book: str = GOU_ZAI,
    hard_book: str = KIEM_LAI,
    book_order: tuple[str, str] | None = None,
    model_fingerprint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fit and persist a canonical, slug/order-invariant CPU calibration artifact."""
    books_dir = Path(books)
    out_root = Path(root)
    out_root.mkdir(parents=True, exist_ok=True)
    fp = dict(model_fingerprint or DEFAULT_MODEL_FINGERPRINT)

    # Order-invariant loading regardless of caller-specified order.
    order = list(book_order) if book_order else [easy_book, hard_book]
    windows_by_role: dict[str, list[dict[str, Any]]] = {}
    excluded_counts: dict[str, int] = {}
    dup_counts: dict[str, int] = {}

    for slug in order:
        if slug in CROSS_BOOKS:
            raise PermissionError(f"cannot calibrate on cross book: {slug}")
        wins, excl_n, dup_n = _load_anchor_windows(books_dir, slug)
        role = "easy" if slug == easy_book else "hard"
        windows_by_role[role] = wins
        excluded_counts[role] = excl_n
        dup_counts[role] = dup_n

    easy_wins = windows_by_role["easy"]
    hard_wins = windows_by_role["hard"]
    anchors = fit_anchors(easy_wins, hard_wins)
    folds = leave_one_quartile_out(easy_wins, hard_wins)
    easy_eval = classify(easy_wins, anchors)
    hard_eval = classify(hard_wins, anchors)

    exclusions_digest = sha256(
        json.dumps(
            {
                "easy_excluded_ids": sorted(excluded_chapters_for_book(easy_book)),
                "hard_excluded_ids": sorted(excluded_chapters_for_book(hard_book)),
                "cross_books": sorted(CROSS_BOOKS),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    # Keep artifact content-free and invariant to anchor slugs or read ordering.
    artifact: dict[str, Any] = {
        "schema_version": 1,
        "feature_version": FEATURE_VERSION,
        "weights": dict(GROUP_WEIGHTS),
        "anchors": anchors,
        "folds": folds,
        "exclusions_digest": exclusions_digest,
        "excluded_counts": excluded_counts,
        "duplicate_counts": dup_counts,
        "cross_reads": 0,
        "anchor_eval": {
            "easy": {
                "score": easy_eval["score"],
                "label": easy_eval["label"],
                "prose_count": easy_eval["prose_count"],
                "drift": _drift(easy_eval),
            },
            "hard": {
                "score": hard_eval["score"],
                "label": hard_eval["label"],
                "prose_count": hard_eval["prose_count"],
                "drift": _drift(hard_eval),
            },
        },
        "separates_anchors": (
            easy_eval["label"] == "easy" and hard_eval["label"] == "hard"
        ),
        "model_fingerprint": fp,
    }
    artifact["digest"] = canonical_calibration_digest(artifact)

    out_path = out_root / "calibration.json"
    out_path.write_text(
        json.dumps(artifact, indent=2, sort_keys=True), encoding="utf-8"
    )
    return artifact
