"""Stratified one-sided block bootstrap and blind review queue (v2133)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from math import ceil
from random import Random
from typing import Any

_TIE_BAND = Decimal("0.05")
_DEEP_DROP = Decimal("-0.50")


def _decimal_score(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValueError("invalid delta")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid delta") from exc
    if not dec.is_finite():
        raise ValueError("invalid delta")
    return dec


def interval(by_book: Mapping[str, Sequence[Sequence[Any]]]) -> tuple[Decimal, Decimal]:
    """Stratified one-sided 95% lower bound over contiguous 3-chapter blocks."""
    groups = [by_book[b] for b in sorted(by_book)]
    if len(groups) < 2 or any(len(g) < 4 for g in groups) or sum(map(len, groups)) < 10:
        raise ValueError("insufficient independent blocks")
    if any(len(block) != 3 for g in groups for block in g):
        raise ValueError("incomplete block")
    strata = [[sum(_decimal_score(v) for v in block) for block in g] for g in groups]
    if not all(v.is_finite() for g in strata for v in g):
        raise ValueError("invalid delta")
    rng = Random(20270101)
    n = 3 * sum(map(len, strata))
    samples = sorted(
        sum(sum(rng.choices(g, k=len(g))) for g in strata) / n for _ in range(10000)
    )
    return sum(map(sum, strata)) / n, samples[499]


@dataclass(frozen=True)
class PairedChapter:
    freeze_digest: str
    book: str
    segment: str
    chapter_id: int
    source_hash: str
    replicate: str
    score_a: Decimal
    score_b: Decimal
    delta: Decimal
    semantics_delta: Decimal | None
    fluency_delta: Decimal | None
    stratum: str
    turn_position: str
    route_a: str
    route_b: str
    has_new_defect: bool = False
    disputed: bool = False
    recovered: bool = False
    contamination_suspect: bool = False


def pair_records(
    manifest_specs: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    *,
    freeze_digest: str,
    replicate: str,
) -> list[PairedChapter]:
    """Pair arm A and B unrounded prose scores strictly against a frozen manifest."""
    expected: dict[tuple[str, str, int], Mapping[str, Any]] = {}
    book_cids: dict[str, set[int]] = defaultdict(set)
    for spec in manifest_specs:
        if spec.get("label", "prose") != "prose":
            raise ValueError("author_note cannot enter independent prose pool")
        book = str(spec["book"])
        segment = str(spec["segment"])
        cid = spec["chapter_id"]
        if type(cid) is not int or cid < 1:
            raise ValueError("invalid chapter_id")
        if cid in book_cids[book]:
            raise ValueError("overlapping segment or duplicate chapter in manifest")
        book_cids[book].add(cid)
        key = (book, segment, cid)
        expected[key] = spec

    grouped: dict[tuple[str, str, int, str], Mapping[str, Any]] = {}
    for rec in records:
        if rec.get("freeze_digest") != freeze_digest:
            raise ValueError("freeze digest mismatch")
        if rec.get("replicate") != replicate:
            raise ValueError("replicate mismatch")
        if rec.get("label", "prose") != "prose":
            raise ValueError("author_note cannot enter independent prose pool")
        arm = str(rec.get("arm"))
        if arm not in ("A", "B"):
            raise ValueError(f"invalid arm: {arm!r}")
        key4 = (str(rec["book"]), str(rec["segment"]), int(rec["chapter_id"]), arm)
        if key4 in grouped:
            raise ValueError("duplicate record for chapter/arm")
        grouped[key4] = rec

    if len(grouped) != 2 * len(expected):
        raise ValueError("missing or extra paired records")

    pairs: list[PairedChapter] = []
    for key in sorted(expected):
        book, segment, cid = key
        spec = expected[key]
        src_hash = str(spec["source_hash"])
        rec_a = grouped.get((book, segment, cid, "A"))
        rec_b = grouped.get((book, segment, cid, "B"))
        if rec_a is None or rec_b is None:
            raise ValueError("unpaired arm record")
        if (
            str(rec_a.get("source_hash")) != src_hash
            or str(rec_b.get("source_hash")) != src_hash
        ):
            raise ValueError("source hash mismatch")
        score_a = _decimal_score(rec_a.get("score"))
        score_b = _decimal_score(rec_b.get("score"))
        vals_a = rec_a.get("values")
        vals_b = rec_b.get("values")
        sem_delta = (
            _decimal_score(vals_b[0]) - _decimal_score(vals_a[0])
            if isinstance(vals_a, Sequence)
            and isinstance(vals_b, Sequence)
            and len(vals_a) >= 2
            and len(vals_b) >= 2
            else None
        )
        flu_delta = (
            _decimal_score(vals_b[1]) - _decimal_score(vals_a[1])
            if isinstance(vals_a, Sequence)
            and isinstance(vals_b, Sequence)
            and len(vals_a) >= 2
            and len(vals_b) >= 2
            else None
        )
        pairs.append(
            PairedChapter(
                freeze_digest=freeze_digest,
                book=book,
                segment=segment,
                chapter_id=cid,
                source_hash=src_hash,
                replicate=replicate,
                score_a=score_a,
                score_b=score_b,
                delta=score_b - score_a,
                semantics_delta=sem_delta,
                fluency_delta=flu_delta,
                stratum=str(spec.get("stratum") or "regular"),
                turn_position=str(rec_b.get("turn_position") or "single"),
                route_a=str(rec_a.get("route") or "unknown"),
                route_b=str(rec_b.get("route") or "unknown"),
                has_new_defect=bool(rec_b.get("has_new_defect", False)),
                disputed=bool(rec_b.get("disputed", False)),
                recovered=bool(rec_b.get("recovered", False)),
                contamination_suspect=bool(rec_b.get("contamination_suspect", False)),
            )
        )
    return pairs


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum(values, Decimal(0)) / Decimal(len(values))


def _group_mean(
    pairs: Sequence[PairedChapter], key_fn: Any
) -> dict[str, Decimal | None]:
    buckets: dict[str, list[Decimal]] = defaultdict(list)
    for item in pairs:
        buckets[str(key_fn(item))].append(item.delta)
    return {k: _mean(buckets[k]) for k in sorted(buckets)}


def summarize_paired(pairs: Sequence[PairedChapter]) -> dict[str, Any]:
    """Report W/T/L (±0.05), min delta, axes, book, stratum, turn, and route means."""
    if not pairs:
        raise ValueError("no paired chapters to summarize")
    wins = sum(1 for p in pairs if p.delta > _TIE_BAND)
    losses = sum(1 for p in pairs if p.delta < -_TIE_BAND)
    ties = len(pairs) - wins - losses
    sem_vals = [p.semantics_delta for p in pairs if p.semantics_delta is not None]
    flu_vals = [p.fluency_delta for p in pairs if p.fluency_delta is not None]
    return {
        "count": len(pairs),
        "wins": wins,
        "ties": ties,
        "losses": losses,
        "tie_band": _TIE_BAND,
        "mean_delta": _mean([p.delta for p in pairs]),
        "min_delta": min(p.delta for p in pairs),
        "semantics_mean_delta": _mean(sem_vals),
        "fluency_mean_delta": _mean(flu_vals),
        "by_book": _group_mean(pairs, lambda p: p.book),
        "by_stratum": _group_mean(pairs, lambda p: p.stratum),
        "by_turn_position": _group_mean(pairs, lambda p: p.turn_position),
        "by_route": _group_mean(pairs, lambda p: f"{p.route_a}->{p.route_b}"),
    }


def build_review_queue(
    pairs: Sequence[PairedChapter], *, seed: int = 20270101
) -> list[dict[str, Any]]:
    """Build mandatory blind human review queue per §7.2."""
    by_stratum: dict[str, list[PairedChapter]] = defaultdict(list)
    for item in sorted(pairs, key=lambda p: (p.book, p.segment, p.chapter_id)):
        by_stratum[item.stratum].append(item)

    rng = Random(seed)
    queue: list[dict[str, Any]] = []
    for stratum in sorted(by_stratum):
        items = by_stratum[stratum]
        small_stratum = len(items) < 5
        selected: dict[tuple[str, str, int], list[str]] = {}
        remaining: list[PairedChapter] = []
        for item in items:
            reasons: list[str] = []
            if item.has_new_defect:
                reasons.append("new_defect")
            if item.disputed:
                reasons.append("disputed")
            if item.recovered:
                reasons.append("recovered")
            if item.contamination_suspect:
                reasons.append("contamination_suspect")
            if item.delta <= _DEEP_DROP:
                reasons.append("drop_ge_0_50")
            if small_stratum:
                reasons.append("small_stratum_lt_5")
            if reasons:
                selected[(item.book, item.segment, item.chapter_id)] = reasons
            else:
                remaining.append(item)
        if remaining:
            sample_n = max(1, ceil(len(remaining) * 0.10))
            for item in rng.sample(remaining, k=min(sample_n, len(remaining))):
                selected[(item.book, item.segment, item.chapter_id)] = [
                    "random_10pct_sample"
                ]
        for item in items:
            key = (item.book, item.segment, item.chapter_id)
            if key in selected:
                queue.append(
                    {
                        "book": item.book,
                        "segment": item.segment,
                        "chapter_id": item.chapter_id,
                        "stratum": item.stratum,
                        "delta": str(item.delta),
                        "reasons": selected[key],
                    }
                )
    return queue
