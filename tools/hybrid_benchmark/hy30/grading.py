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
) -> dict[str, dict[str, Any]]:
    """Blind candidate outputs, isolate mapping under blind/, and resolve ratings strictly."""
    if len(set(reviewer_ids)) != 3:
        raise ValueError("reviewer_ids must contain three distinct reviewers")
    # Deduplicate only when BOTH text content AND grading context identity match.
    dedup_key_to_names: dict[tuple[str, ...], list[str]] = {}
    dedup_key_to_text: dict[tuple[str, ...], str] = {}
    dedup_key_to_identity: dict[tuple[str, ...], dict[str, Any]] = {}
    for name in sorted(candidates):
        ident = context_identities[name]
        text = candidates[name]
        c_hash = sha256(text.encode("utf-8")).hexdigest()
        if ident.get("content_hash") != c_hash:
            raise ValueError(f"content_hash mismatch for candidate {name}")
        dk = tuple(str(ident[f]) for f in IDENTITY_FIELDS)
        dedup_key_to_names.setdefault(dk, []).append(name)
        dedup_key_to_text[dk] = text
        dedup_key_to_identity[dk] = dict(ident)

    # Sort keys deterministically before calling score.blind with per-chapter seed.
    slot_inputs = {
        "|".join(dk): dedup_key_to_text[dk] for dk in sorted(dedup_key_to_text)
    }
    blinded_texts, opaque_to_slot = blind(slot_inputs, seed=seed)
    slot_to_dk = {"|".join(dk): dk for dk in dedup_key_to_text}

    # Persist private mapping separately under blind/ (never passed to reviewer_call).
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", chapter_key)
    atomic_write_text(
        Path(run_root) / "blind" / f"{safe_name}.json",
        json.dumps(
            {"chapter_key": chapter_key, "seed": seed, "mapping": opaque_to_slot},
            indent=2,
            sort_keys=True,
        ),
    )

    sample_ident = next(iter(dedup_key_to_identity.values()))
    r1_map = reviewer_call(reviewer_ids[0], blinded_texts, sample_ident)
    r2_map = reviewer_call(reviewer_ids[1], blinded_texts, sample_ident)
    judge_map: dict[str, dict[str, Any]] | None = None

    results: dict[str, dict[str, Any]] = {}
    for opaque_id, slot_key in opaque_to_slot.items():
        dk = slot_to_dk[slot_key]
        ident = dedup_key_to_identity[dk]
        is_note = ident["label"] == "author_note"
        rev_pair = [
            r for r in (r1_map.get(opaque_id), r2_map.get(opaque_id)) if r is not None
        ]
        adj = None
        if len(rev_pair) == 2:
            check_rating(rev_pair[0], note=is_note)
            check_rating(rev_pair[1], note=is_note)
            if needs_judge(rev_pair[0], rev_pair[1], is_note=is_note):
                if judge_map is None:
                    judge_map = reviewer_call(
                        reviewer_ids[2], blinded_texts, sample_ident
                    )
                adj = judge_map.get(opaque_id)
        resolved = resolve_product_rating(
            identity=ident, reviews=rev_pair, adjudication=adj
        )
        for real_name in dedup_key_to_names[dk]:
            results[real_name] = dict(resolved)
    return results
