"""Keyed paired alignment, 9-block cluster bootstrap, sensitivity, and 40-ch drift."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from math import isfinite
from random import Random
from statistics import fmean
from typing import Any

from .suite import BLOCKS, Block


def _d(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _dmean(values: list[Decimal]) -> Decimal:
    return sum(values, Decimal("0")) / Decimal(len(values))


BOOTSTRAP_SEED = 20261231
BOOTSTRAP_DRAWS = 10_000


def intervals(
    blocks: list[list[tuple[float, float]]],
) -> list[tuple[float, float]]:
    """Compute coupled 95% percentile bootstrap CIs resampling 9 prose blocks with replacement."""
    if len(blocks) != 9 or not all(blocks):
        raise ValueError("missing prose block")
    if any(len(row) != 2 or not all(map(isfinite, row)) for b in blocks for row in b):
        raise ValueError("invalid delta")
    rng = Random(BOOTSTRAP_SEED)
    samples: tuple[list[float], list[float]] = ([], [])
    for _ in range(BOOTSTRAP_DRAWS):
        draw = rng.choices(blocks, k=9)
        for i in (0, 1):
            vals = [_d(row[i]) for block in draw for row in block]
            samples[i].append(float(_dmean(vals)))
    return [(v[249], v[9749]) for v in map(sorted, samples)]


def _rating_key(row: dict[str, Any]) -> tuple[str, str, str, str, int, str, str]:
    return (
        str(row["machine"]),
        str(row["freeze"]),
        str(row["block"]),
        str(row["book"]),
        int(row["chapter"]),
        str(row["stage"]),
        str(row["branch"]),
    )


def build_paired_table(
    ratings: list[dict[str, Any]],
    manifest_blocks: tuple[Block, ...] = tuple(b for b in BLOCKS if b.phase == "main"),
    source_digests: dict[tuple[str, int], str] | None = None,
    *,
    machine: str,
    freeze: str,
    require_final: bool = True,
) -> dict[str, Any]:
    """Align ratings strictly by canonical tuple key, verifying full coverage including notes."""
    index: dict[tuple[str, str, str, str, int, str, str], dict[str, Any]] = {}
    for row in ratings:
        key = _rating_key(row)
        if key in index:
            raise ValueError(f"duplicate rating key: {key}")
        index[key] = row

    stages = ("L", "H") if require_final else ("L",)
    missing: list[tuple[str, str, int, str, str]] = []
    source_mismatch: list[tuple[str, int]] = []
    block_rows: list[dict[str, Any]] = []

    for blk in manifest_blocks:
        entries: list[dict[str, Any]] = []
        for cid in blk.ids:
            expected_src = (
                source_digests.get((blk.book, cid))
                if source_digests is not None
                else None
            )
            stage_map: dict[str, dict[str, dict[str, Any]]] = {}
            ch_complete = True
            for stage in stages:
                branch_map: dict[str, dict[str, Any]] = {}
                for branch in ("G", "T"):
                    k = (machine, freeze, blk.key, blk.book, cid, stage, branch)
                    rec = index.get(k)
                    if rec is None or rec.get("status") not in {
                        "scored",
                        "note_checked",
                    }:
                        missing.append((blk.key, blk.book, cid, stage, branch))
                        ch_complete = False
                        continue
                    if expected_src and rec.get("source_hash") != expected_src:
                        source_mismatch.append((blk.book, cid))
                        ch_complete = False
                        continue
                    branch_map[branch] = rec
                stage_map[stage] = branch_map
            if ch_complete:
                g_l = stage_map["L"]["G"]
                t_l = stage_map["L"]["T"]
                label = str(t_l["label"])
                if g_l["label"] != label:
                    raise ValueError(f"label mismatch at {blk.book}:{cid} L")
                row_out: dict[str, Any] = {
                    "block": blk.key,
                    "book": blk.book,
                    "chapter": cid,
                    "label": label,
                    "raw_cjk": int(t_l.get("raw_cjk") or 0),
                    "L": {"G": g_l, "T": t_l},
                }
                if require_final:
                    g_h = stage_map["H"]["G"]
                    t_h = stage_map["H"]["T"]
                    if g_h["label"] != label or t_h["label"] != label:
                        raise ValueError(f"label mismatch at {blk.book}:{cid} H")
                    row_out["H"] = {"G": g_h, "T": t_h}
                entries.append(row_out)
        block_rows.append({"block": blk.key, "book": blk.book, "entries": entries})

    return {
        "complete": not missing and not source_mismatch,
        "missing": missing,
        "source_mismatch": source_mismatch,
        "blocks": block_rows,
        "require_final": require_final,
    }


def _wtl(deltas: list[float]) -> dict[str, int]:
    return {
        "win": sum(1 for d in deltas if d > 0),
        "tie": sum(1 for d in deltas if d == 0),
        "loss": sum(1 for d in deltas if d < 0),
    }


def _axis_deltas(entries: list[dict[str, Any]], stage: str) -> list[str] | None:
    vecs = [(e[stage]["T"].get("vector"), e[stage]["G"].get("vector")) for e in entries]
    if not all(
        t is not None and g is not None and len(t) == 5 and len(g) == 5 for t, g in vecs
    ):
        return None
    return [str(_dmean([_d(t[i]) - _d(g[i]) for t, g in vecs])) for i in range(5)]


def _stage_stats(entries: list[dict[str, Any]], stage: str) -> dict[str, Any]:
    deltas = [_d(e[stage]["T"]["score"]) - _d(e[stage]["G"]["score"]) for e in entries]
    by_book: dict[str, list[Decimal]] = defaultdict(list)
    for e, d in zip(entries, deltas, strict=True):
        by_book[e["book"]].append(d)
    total_cjk = sum(int(e.get("raw_cjk") or 0) for e in entries)
    err_t = sum(int(e[stage]["T"].get("errors") or 0) for e in entries)
    err_g = sum(int(e[stage]["G"].get("errors") or 0) for e in entries)
    return {
        "mean_delta": float(_dmean(deltas)),
        "book_equal_delta": float(_dmean([_dmean(v) for v in by_book.values()])),
        "win_tie_loss": _wtl([float(d) for d in deltas]),
        "axis_deltas": _axis_deltas(entries, stage),
        "errors_t": err_t,
        "errors_g": err_g,
        "errors_per_1k_cjk_t": (1000.0 * err_t / total_cjk) if total_cjk > 0 else None,
        "errors_per_1k_cjk_g": (1000.0 * err_g / total_cjk) if total_cjk > 0 else None,
        "leave_one_book_out": {
            drop: float(
                _dmean(
                    [
                        d
                        for e, d in zip(entries, deltas, strict=True)
                        if e["book"] != drop
                    ]
                )
            )
            for drop in sorted(by_book)
            if any(e["book"] != drop for e in entries)
        },
    }


def summarize_main_pairs(table: dict[str, Any]) -> dict[str, Any]:
    """Summarize Gate 2 (L-only) or Gate 3 (coupled L & H) paired results."""
    if not table["complete"]:
        return {
            "status": "incomplete",
            "missing": table["missing"],
            "source_mismatch": table["source_mismatch"],
        }
    prose_blocks: list[list[dict[str, Any]]] = []
    all_prose: list[dict[str, Any]] = []
    note_count = 0
    per_block: list[dict[str, Any]] = []
    for b in table["blocks"]:
        prose = [e for e in b["entries"] if e["label"] == "prose"]
        note_count += len(b["entries"]) - len(prose)
        prose_blocks.append(prose)
        all_prose.extend(prose)
        blk_summary: dict[str, Any] = {
            "block": b["block"],
            "book": b["book"],
            "prose_count": len(prose),
            "note_count": len(b["entries"]) - len(prose),
        }
        if prose:
            blk_summary["delta_L"] = float(
                _dmean(
                    [_d(e["L"]["T"]["score"]) - _d(e["L"]["G"]["score"]) for e in prose]
                )
            )
            if table["require_final"]:
                blk_summary["delta_H"] = float(
                    _dmean(
                        [
                            _d(e["H"]["T"]["score"]) - _d(e["H"]["G"]["score"])
                            for e in prose
                        ]
                    )
                )
        per_block.append(blk_summary)

    if not all_prose:
        return {
            "status": "incomplete",
            "reason": "no_prose_entries",
            "note_count": note_count,
        }

    result: dict[str, Any] = {
        "status": "ok",
        "prose_count": len(all_prose),
        "note_count": note_count,
        "L": _stage_stats(all_prose, "L"),
        "per_block": per_block,
    }
    if not table["require_final"]:
        result["interval"] = "pending"
        return result

    result["H"] = _stage_stats(all_prose, "H")
    if all(len(pb) > 0 for pb in prose_blocks) and len(prose_blocks) == 9:
        delta_blocks = [
            [
                (
                    float(_d(e["L"]["T"]["score"]) - _d(e["L"]["G"]["score"])),
                    float(_d(e["H"]["T"]["score"]) - _d(e["H"]["G"]["score"])),
                )
                for e in pb
            ]
            for pb in prose_blocks
        ]
        ci_l, ci_h = intervals(delta_blocks)
        result["ci_L"] = ci_l
        result["ci_H"] = ci_h
    else:
        result["ci_L"] = None
        result["ci_H"] = None
        result["ci_warning"] = "prose_block_empty"
    return result


def summarize_continuous_40(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize longitudinal drift across a single 40-chapter sequence (never pooled into 45)."""
    ordered = sorted(entries, key=lambda e: int(e["chapter"]))
    prose = [e for e in ordered if e.get("label") == "prose"]
    blocks_5 = [
        {
            "start": prose[i]["chapter"],
            "end": prose[min(i + 4, len(prose) - 1)]["chapter"],
            "mean_delta_L": fmean(e["delta_L"] for e in prose[i : i + 5]),
        }
        for i in range(0, len(prose), 5)
    ]
    first_10 = prose[:10]
    last_10 = prose[-10:] if len(prose) >= 10 else prose
    milestones = {
        str(e["chapter"]): {"delta_L": e["delta_L"], "delta_H": e.get("delta_H")}
        for e in ordered
        if int(e["chapter"]) in {1019, 1039} and e.get("label") == "prose"
    }
    return {
        "count": len(ordered),
        "prose_count": len(prose),
        "blocks_5": blocks_5,
        "first_10_mean_delta_L": fmean(e["delta_L"] for e in first_10)
        if first_10
        else None,
        "last_10_mean_delta_L": fmean(e["delta_L"] for e in last_10)
        if last_10
        else None,
        "milestones": milestones,
    }
