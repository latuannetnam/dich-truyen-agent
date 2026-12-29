"""Pre-prompt provisional glossary mining and verified delta overlay for easy-v1."""

from __future__ import annotations

from hashlib import sha256
import inspect
import re
from typing import Any

from dich_truyen_agent.orchestrator.hybrid_glossary import (
    extract_current_chapter_candidates,
)

MAX_LOOKAHEAD_CHAPTERS = 10
MAX_BATCH_CANDIDATES = 150
_ARCHAIC_FORBIDDEN_PRONOUN_RE = re.compile(
    r"(?<!\w)(?:tôi|chúng tôi|bọn tôi|tụi tôi|chúng mình|tụi mình|anh ấy|cô ấy|chị ấy|cậu ấy|anh ta|cô ta|cậu ta|ông ấy|bà ấy|ông ta|bà ta|em ấy|cậu)(?!\w)",
    re.IGNORECASE,
)


def _has_modern_pronoun(value: str | None) -> bool:
    return bool(value and _ARCHAIC_FORBIDDEN_PRONOUN_RE.search(str(value)))


def sanitize_archaic_pronoun_fields(
    terms: dict[str, Any], *, tone: str | None = None
) -> dict[str, Any]:
    """Strip modern Vietnamese pronouns from mined narrator/dialogue fields when tone is archaic."""
    if str(tone or "").strip().lower() != "archaic":
        return dict(terms or {})
    cleaned: dict[str, Any] = {}
    for src, entry in (terms or {}).items():
        if isinstance(entry, dict):
            updated = dict(entry)
            if _has_modern_pronoun(updated.get("narrator_pronoun")):
                updated["narrator_pronoun"] = None
            if _has_modern_pronoun(updated.get("dialogue_pronouns")):
                updated["dialogue_pronouns"] = None
            cleaned[src] = updated
        elif hasattr(entry, "model_copy"):
            upd: dict[str, Any] = {}
            if _has_modern_pronoun(getattr(entry, "narrator_pronoun", None)):
                upd["narrator_pronoun"] = None
            if _has_modern_pronoun(getattr(entry, "dialogue_pronouns", None)):
                upd["dialogue_pronouns"] = None
            cleaned[src] = entry.model_copy(update=upd) if upd else entry
        else:
            cleaned[src] = entry
    return cleaned


def _canonical_terms(locked: dict[str, Any]) -> tuple[set[str], set[str]]:
    sources: set[str] = set()
    rejected_aliases: set[str] = set()
    for src, entry in (locked or {}).items():
        s = str(src).strip()
        if s:
            sources.add(s)
        if isinstance(entry, dict):
            for key in ("rejected_aliases", "forbidden_aliases"):
                vals = entry.get(key) or []
                for v in vals:
                    vs = str(v).strip()
                    if vs:
                        rejected_aliases.add(vs)
    return sources, rejected_aliases


def _validate_local_decisions(
    raw_resp: Any, allowed_terms: set[str], rejected_aliases: set[str]
) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    """Validate local JSON strictly: drop out-of-batch keys, duplicates, and conflicts."""
    if not isinstance(raw_resp, dict):
        raise ValueError("local glossary response must be a dict")
    accepted_raw = raw_resp.get("accepted")
    if accepted_raw is None:
        accepted_raw = []
    if not isinstance(accepted_raw, list):
        raise ValueError("accepted must be a list")

    proposed: dict[str, dict[str, Any]] = {}
    unresolved: list[str] = []
    ephemeral_rejected: list[str] = []
    seen_sources: set[str] = set()

    for item in accepted_raw:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source") or "").strip()
        trans = str(item.get("translation") or "").strip()
        if not src or src not in allowed_terms or src in seen_sources:
            continue
        seen_sources.add(src)
        if not trans:
            unresolved.append(src)
            continue
        if trans in rejected_aliases:
            unresolved.append(src)
            continue
        proposed[src] = {
            "source": src,
            "translation": trans,
            "category": str(item.get("category") or "term").strip(),
            "origin": "local_provisional",
        }

    for item in raw_resp.get("unresolved") or []:
        src = str(item).strip()
        if src in allowed_terms and src not in seen_sources and src not in unresolved:
            unresolved.append(src)
            seen_sources.add(src)

    # Local rejections are intentionally ephemeral (never persisted to permanent stop-list).
    for item in raw_resp.get("rejected") or []:
        src = str(item).strip()
        if (
            src in allowed_terms
            and src not in seen_sources
            and src not in ephemeral_rejected
        ):
            ephemeral_rejected.append(src)
            seen_sources.add(src)

    return proposed, unresolved, ephemeral_rejected


def _format_existing_glossary(locked: dict[str, Any]) -> str:
    lines: list[str] = []
    for src, entry in (locked or {}).items():
        s = str(src).strip()
        if not s:
            continue
        if isinstance(entry, dict):
            trans = str(entry.get("translation") or "").strip()
            cat = str(entry.get("category") or "other")
            if trans:
                lines.append(f"- {s} => {trans} ({cat})")
        elif isinstance(entry, str) and entry.strip():
            lines.append(f"- {s} => {entry.strip()}")
    return "\n".join(lines)


def _uses_llama_glossary_kwonly(fn: Any) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    params = sig.parameters
    return (
        "chapter_id" in params
        and "candidates" in params
        and params["chapter_id"].kind is inspect.Parameter.KEYWORD_ONLY
    )


def _adapt_llama_glossary_result(raw_local: Any) -> dict[str, Any]:
    if not isinstance(raw_local, tuple) or len(raw_local) < 2:
        raise ValueError("unexpected llama extract_glossary_local return shape")
    terms_dict, rejected_list = raw_local[0], raw_local[1]
    accepted: list[dict[str, Any]] = []
    if isinstance(terms_dict, dict):
        for src, term in terms_dict.items():
            if isinstance(term, dict):
                trans = str(term.get("translation") or "").strip()
                cat = str(term.get("category") or "term").strip()
            else:
                trans = str(getattr(term, "translation", "") or "").strip()
                cat = str(getattr(term, "category", "term") or "term").strip()
            accepted.append(
                {
                    "source": str(src).strip(),
                    "translation": trans,
                    "category": cat,
                }
            )
    return {
        "accepted": accepted,
        "unresolved": [],
        "rejected": [str(x).strip() for x in (rejected_list or []) if str(x).strip()],
    }


def prepare_terms(
    chapter: int,
    raw: str,
    ahead: list[str],
    locked: dict[str, Any],
    *,
    local: object,
    review: object,
    rejected_confirmed: set[str] | None = None,
    lookahead_cap: int = MAX_LOOKAHEAD_CHAPTERS,
    batch_cap: int = MAX_BATCH_CANDIDATES,
) -> dict[str, Any]:
    """Mine provisional glossary terms strictly BEFORE building the chapter prompt.

    Lookahead chapters are inspected ONLY on CPU for occurrence frequency. Future
    prose and future-only terms are never passed to ``local`` or ``review``.
    """
    base_hash = sha256((raw or "").encode("utf-8")).hexdigest()
    existing_terms, rejected_aliases = _canonical_terms(locked)
    confirmed_stop = set(rejected_confirmed or ())

    bounded_lookahead = min(MAX_LOOKAHEAD_CHAPTERS, max(0, int(lookahead_cap)))
    bounded_batch = min(MAX_BATCH_CANDIDATES, max(0, int(batch_cap)))

    candidates = extract_current_chapter_candidates(
        raw or "",
        ahead,
        existing_terms=existing_terms,
        rejected_terms=confirmed_stop,
        lookahead_cap=bounded_lookahead,
        batch_cap=bounded_batch,
    )
    if not candidates:
        return {
            "chapter_id": int(chapter),
            "base_hash": base_hash,
            "proposed": {},
            "unresolved": [],
            "rejected": [],
            "status": "ok",
            "calls_local": 0,
            "calls_review": 0,
        }

    allowed_terms = {c.term for c in candidates}
    local_payload = {
        "chapter_id": int(chapter),
        "candidates": [c.to_dict() for c in candidates],
    }

    calls_local = 0
    calls_review = 0
    proposed: dict[str, dict[str, Any]] = {}
    unresolved: list[str] = []
    rejected: list[str] = []

    if local is not None and hasattr(local, "extract_glossary_local"):
        calls_local = 1
        try:
            fn = local.extract_glossary_local
            if _uses_llama_glossary_kwonly(fn):
                raw_tuple = fn(
                    chapter_id=int(chapter),
                    candidates=[c.to_dict() for c in candidates],
                    existing_glossary_text=_format_existing_glossary(locked),
                    balanced=True,
                )
                raw_local = _adapt_llama_glossary_result(raw_tuple)
            else:
                raw_local = fn(local_payload)
            proposed, unresolved, rejected = _validate_local_decisions(
                raw_local, allowed_terms, rejected_aliases
            )
        except Exception:
            # Discard failed overlay cleanly; do not invent permanent rejections.
            return {
                "chapter_id": int(chapter),
                "base_hash": base_hash,
                "proposed": {},
                "unresolved": sorted(allowed_terms),
                "rejected": [],
                "status": "failed",
                "calls_local": calls_local,
                "calls_review": 0,
            }
    else:
        unresolved = sorted(allowed_terms)

    # Group important unresolved items into at most ONE agy arbitration turn.
    if unresolved and review is not None:
        calls_review = 1
        review_payload = {
            "chapter_id": int(chapter),
            "candidate_hash": base_hash,
            "candidates": [
                c.to_dict() for c in candidates if c.term in set(unresolved)
            ],
        }
        try:
            rev_resp = (
                review(review_payload)
                if callable(review)
                else review.request(review_payload)
            )
        except Exception:
            rev_resp = {"status": "error"}
        if isinstance(rev_resp, dict) and rev_resp.get("status") == "ok":
            rev_body = rev_resp.get("result") or {}
            still_unresolved: list[str] = []
            resolved_by_review: set[str] = set()
            for item in rev_body.get("accepted") or []:
                if not isinstance(item, dict):
                    continue
                src = str(item.get("source") or "").strip()
                trans = str(item.get("translation") or "").strip()
                if (
                    src in set(unresolved)
                    and src not in existing_terms
                    and trans
                    and trans not in rejected_aliases
                ):
                    proposed[src] = {
                        "source": src,
                        "translation": trans,
                        "category": str(item.get("category") or "term").strip(),
                        "origin": "agy_adjudicated",
                    }
                    resolved_by_review.add(src)
            for item in rev_body.get("rejected") or []:
                src = str(item).strip()
                if src in set(unresolved) and src not in resolved_by_review:
                    rejected.append(src)
                    resolved_by_review.add(src)
            for src in unresolved:
                if src not in resolved_by_review:
                    still_unresolved.append(src)
            unresolved = still_unresolved

    return {
        "chapter_id": int(chapter),
        "base_hash": base_hash,
        "proposed": proposed,
        "unresolved": unresolved,
        "rejected": rejected,
        "status": "ok",
        "calls_local": calls_local,
        "calls_review": calls_review,
    }


def verified_delta(
    overlay: dict[str, Any],
    final: str,
    locked: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Keep only overlay terms proven in final text and safe against locked canonicals."""
    if not isinstance(overlay, dict) or overlay.get("status") != "ok":
        return {}
    if not final:
        return {}
    existing_terms, rejected_aliases = _canonical_terms(locked)
    proposed = overlay.get("proposed") or {}
    verified: dict[str, dict[str, Any]] = {}
    for src, entry in proposed.items():
        s = str(src).strip()
        if not s or s in existing_terms:
            continue
        if not isinstance(entry, dict):
            continue
        trans = str(entry.get("translation") or "").strip()
        if not trans or trans in rejected_aliases:
            continue
        if trans not in final:
            continue
        verified[s] = dict(entry)
    return verified
