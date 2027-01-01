"""Strict blind rating validation, isolation checks, and adjudication wrapper for hy30."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

from dich_truyen_agent.orchestrator.final_qa import SEVERE_DEFECT_CODES
from dich_truyen_agent.storage import atomic_write_text
from tools.hybrid_benchmark.score import NOTE_CHECKS, blind, chapter_score
from tools.hybrid_benchmark.v2120.grading import (
    extract_finding_code,
    needs_judge,
    rate,
)

_FINDING_LOC_RE = re.compile(r"^\s*\[([a-zA-Z0-9_-]+)@(s\d+)\]\s+\S")
_VALID_CODES = frozenset(c.lower() for c in SEVERE_DEFECT_CODES)
IDENTITY_FIELDS: tuple[str, ...] = (
    "source_hash",
    "rubric",
    "glossary_hash",
    "label",
    "context_hash",
    "content_hash",
)


def check_rating(r: dict[str, Any], note: bool = False) -> None:
    """Validate one blind reviewer payload strictly without fabricating or coercing values."""
    if not isinstance(r.get("reviewer"), str) or not r["reviewer"].strip():
        raise ValueError("reviewer")
    if note:
        checks = r.get("note_checks")
        if not isinstance(checks, dict) or not all(
            type(checks.get(k)) is bool for k in NOTE_CHECKS
        ):
            raise ValueError("note schema")
        return
    values = r.get("values")
    if not isinstance(values, list) or len(values) != 5:
        raise ValueError("missing dimensions")
    chapter_score(tuple(values))
    if type(r.get("brackets_ok")) is not bool:
        raise ValueError("brackets")
    if type(r.get("errors")) is not int or not isinstance(r.get("findings"), list):
        raise ValueError("findings schema")
    if r["errors"] != len(r["findings"]):
        raise ValueError("finding count")
    for item in r["findings"]:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("invalid finding entry")
        m = _FINDING_LOC_RE.match(item)
        if not m:
            raise ValueError(f"finding missing [CODE@sK] location: {item!r}")
        code = m.group(1).lower()
        if code not in _VALID_CODES:
            raise ValueError(f"unknown severe defect code: {code!r}")


def _mean_vector(first: list[float], second: list[float]) -> list[float]:
    return [(float(a) + float(b)) / 2.0 for a, b in zip(first, second, strict=True)]


def _check_identity_match(left: dict[str, Any], right: dict[str, Any]) -> None:
    for field in IDENTITY_FIELDS:
        lv = left.get(field)
        rv = right.get(field)
        if not lv or not rv or lv != rv:
            raise ValueError(f"rating identity mismatch on {field}")


def resolve_product_rating(
    *,
    identity: dict[str, Any],
    reviews: list[dict[str, Any]],
    adjudication: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate two independent ratings (+ optional judge) and keep the 5-axis vector."""
    for field in IDENTITY_FIELDS:
        if not identity.get(field):
            raise ValueError(f"missing identity field: {field}")
    label = str(identity["label"])
    if label not in {"prose", "author_note"}:
        raise ValueError(f"invalid label: {label!r}")
    is_note = label == "author_note"

    if len(reviews) != 2:
        return {
            "status": "incomplete",
            "reason": "missing_review",
            "label": label,
            "score": None,
            "vector": None,
            "errors": None,
            "brackets_ok": None,
        }

    r1, r2 = reviews
    if r1.get("identity") is not None:
        _check_identity_match(identity, r1["identity"])
    if r2.get("identity") is not None:
        _check_identity_match(identity, r2["identity"])
    check_rating(r1, note=is_note)
    check_rating(r2, note=is_note)
    if r1["reviewer"].strip() == r2["reviewer"].strip():
        raise ValueError("independent blind reviews must come from distinct reviewers")

    disagree = needs_judge(r1, r2, is_note=is_note)
    if disagree:
        if adjudication is None:
            return {
                "status": "incomplete",
                "reason": "missing_adjudication",
                "label": label,
                "score": None,
                "vector": None,
                "errors": None,
                "brackets_ok": None,
            }
        if adjudication.get("identity") is not None:
            _check_identity_match(identity, adjudication["identity"])
        check_rating(adjudication, note=is_note)
        if adjudication["reviewer"].strip() in {
            r1["reviewer"].strip(),
            r2["reviewer"].strip(),
        }:
            raise ValueError("adjudicator must be distinct from both reviewers")

    rated = rate({"reviews": [r1, r2], "adjudication": adjudication}, label)
    if is_note:
        return {
            **rated,
            "vector": None,
            "findings": [],
            "identity": dict(identity),
        }

    vector = (
        [float(v) for v in adjudication["values"]]
        if disagree and adjudication is not None
        else _mean_vector(r1["values"], r2["values"])
    )
    codes = sorted(extract_finding_code(x) for x in rated.get("findings") or [])
    return {
        **rated,
        "vector": vector,
        "finding_codes": codes,
        "identity": dict(identity),
    }


def grade_blind_bundle(
    run_root: Path,
    *,
    chapter_key: str,
    seed: int,
    candidates: dict[str, str],
    context_identities: dict[str, dict[str, Any]],
    reviewer_call: Callable[
        [str, dict[str, str], dict[str, Any]], dict[str, dict[str, Any]]
    ],
    reviewer_ids: tuple[str, str, str] = ("rev1", "rev2", "judge"),
    separate_orders: bool = False,
) -> dict[str, dict[str, Any]]:
    """Blind candidate outputs, isolate mapping under blind/, and resolve ratings strictly."""
    if len(set(reviewer_ids)) != 3:
        raise ValueError("reviewer_ids must contain three distinct reviewers")
    # Partition by grading context identity so reviewers always receive matching glossary/label (C5).
    ctx_fields = ("source_hash", "rubric", "glossary_hash", "label", "context_hash")
    partitions: dict[tuple[str, ...], list[str]] = {}
    for name in sorted(candidates):
        ident = context_identities[name]
        text = candidates[name]
        c_hash = sha256(text.encode("utf-8")).hexdigest()
        if ident.get("content_hash") != c_hash:
            raise ValueError(f"content_hash mismatch for candidate {name}")
        pk = tuple(str(ident[f]) for f in ctx_fields)
        partitions.setdefault(pk, []).append(name)

    results: dict[str, dict[str, Any]] = {}
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", chapter_key)
    for part_idx, pk in enumerate(sorted(partitions)):
        names_in_part = partitions[pk]
        dedup_by_hash: dict[str, list[str]] = {}
        hash_to_text: dict[str, str] = {}
        hash_to_ident: dict[str, dict[str, Any]] = {}
        for name in names_in_part:
            ident = context_identities[name]
            h = str(ident["content_hash"])
            dedup_by_hash.setdefault(h, []).append(name)
            hash_to_text[h] = candidates[name]
            hash_to_ident[h] = dict(ident)

        blinded_texts, opaque_to_hash = blind(
            {h: hash_to_text[h] for h in sorted(hash_to_text)},
            seed=seed + part_idx,
        )
        # Persist private mapping per partition under blind/ (never passed to reviewer_call).
        suffix = f"_{part_idx}" if len(partitions) > 1 else ""
        atomic_write_text(
            Path(run_root) / "blind" / f"{safe_name}{suffix}.json",
            json.dumps(
                {
                    "chapter_key": chapter_key,
                    "partition": part_idx,
                    "seed": seed + part_idx,
                    "mapping": opaque_to_hash,
                },
                indent=2,
                sort_keys=True,
            ),
        )

        part_ident = next(iter(hash_to_ident.values()))

        def review(index, texts):
            if not separate_orders:
                return reviewer_call(reviewer_ids[index], texts, part_ident)
            keys = list(texts)
            if index == 1:
                keys.reverse()
            mapping = {f"v{index}-{i}": key for i, key in enumerate(keys)}
            atomic_write_text(
                Path(run_root) / "blind" / f"{safe_name}{suffix}-review{index}.json",
                json.dumps(mapping, sort_keys=True),
            )
            ballots = reviewer_call(
                reviewer_ids[index],
                {k: texts[v] for k, v in mapping.items()},
                part_ident,
            )
            if ballots.keys() != mapping.keys():
                raise ValueError("invalid ballot coverage")
            return {mapping[k]: v for k, v in ballots.items()}

        r1_map = review(0, blinded_texts)
        r2_map = review(1, blinded_texts)
        disputed = {}
        for opaque_id, content_hash in opaque_to_hash.items():
            ident = hash_to_ident[content_hash]
            is_note = ident["label"] == "author_note"
            rev_pair = [
                r
                for r in (r1_map.get(opaque_id), r2_map.get(opaque_id))
                if r is not None
            ]
            if len(rev_pair) == 2:
                check_rating(rev_pair[0], note=is_note)
                check_rating(rev_pair[1], note=is_note)
                if needs_judge(rev_pair[0], rev_pair[1], is_note=is_note):
                    disputed[opaque_id] = blinded_texts[opaque_id]
            else:
                raise ValueError("exactly two independent blind reviews are required")

        judge_map = review(2, disputed) if disputed else {}
        for opaque_id, content_hash in opaque_to_hash.items():
            resolved = resolve_product_rating(
                identity=hash_to_ident[content_hash],
                reviews=[r1_map[opaque_id], r2_map[opaque_id]],
                adjudication=judge_map.get(opaque_id)
                if opaque_id in disputed
                else None,
            )
            for real_name in dedup_by_hash[content_hash]:
                results[real_name] = dict(resolved)
    return results
