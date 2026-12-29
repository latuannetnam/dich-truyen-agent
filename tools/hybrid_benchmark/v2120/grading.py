"""v2.12.0 blind grading accepting brackets_ok=False as valid failing evidence."""

from __future__ import annotations

import math
import re
from typing import Any

from tools.hybrid_benchmark.score import NOTE_CHECKS, chapter_score

_FINDING_CODE_RE = re.compile(r"^\s*\[([a-zA-Z0-9_-]+)(?:@[^\]]+)?\]")


def extract_finding_code(item: Any) -> str:
    """Extract canonical defect code from '[CODE@sK] ...' (falling back to stripped string)."""
    text = str(item or "").strip()
    m = _FINDING_CODE_RE.match(text)
    if m:
        return m.group(1).strip().lower()
    return text.lower()


def _score_values(rating: dict[str, Any]) -> float:
    return chapter_score(tuple(rating["values"]))


def _is_note_passed(rating: dict[str, Any]) -> bool:
    if "note_checks" in rating and isinstance(rating["note_checks"], dict):
        checks = rating["note_checks"]
        return all(bool(checks.get(k, False)) for k in NOTE_CHECKS)
    if "note_passed" in rating:
        return bool(rating["note_passed"])
    return all(bool(rating.get(k, False)) for k in NOTE_CHECKS)


def needs_judge(a: dict[str, Any], b: dict[str, Any], *, is_note: bool = False) -> bool:
    """Return True when two independent blind ratings disagree materially."""
    if is_note:
        return _is_note_passed(a) != _is_note_passed(b)
    if int(a.get("errors", 0)) != int(b.get("errors", 0)):
        return True
    if bool(a.get("brackets_ok", True)) != bool(b.get("brackets_ok", True)):
        return True
    codes_a = sorted(extract_finding_code(x) for x in (a.get("findings") or []))
    codes_b = sorted(extract_finding_code(x) for x in (b.get("findings") or []))
    if codes_a != codes_b:
        return True
    sa = _score_values(a)
    sb = _score_values(b)
    gap = abs(sa - sb)
    return gap >= 1.0 or math.isclose(gap, 1.0, rel_tol=0.0, abs_tol=1e-12)


def artifact_key(
    book: str, chapter_id: int, branch: str, stage: str, content_hash: str
) -> tuple[str, int, str, str, str]:
    return (str(book), int(chapter_id), str(branch), str(stage), str(content_hash))


def rate(product: dict[str, Any], label: str) -> dict[str, Any]:
    """Resolve two independent blind reviews (+ optional judge) for prose or author_note."""
    reviews = list(product.get("reviews") or [])
    if len(reviews) != 2:
        raise ValueError("exactly two independent blind reviews are required")
    first, second = reviews
    r1 = first.get("reviewer")
    r2 = second.get("reviewer")
    if r1 and r2 and r1 == r2:
        raise ValueError("independent blind reviews must come from distinct reviewers")

    is_note = label == "author_note"
    adjudication = product.get("adjudication")

    if needs_judge(first, second, is_note=is_note):
        if not adjudication:
            raise ValueError("adjudication required when reviewers disagree")
        chosen = adjudication
        adjudicated = True
    else:
        chosen = first
        adjudicated = False

    if is_note:
        return {
            "label": "author_note",
            "status": "note_checked",
            "note_passed": _is_note_passed(chosen),
            "adjudicated": adjudicated,
            "score": None,
            "errors": 0 if _is_note_passed(chosen) else 1,
            "brackets_ok": True,
        }

    # Accept brackets_ok=False as valid failing evidence (still retains numeric score).
    if adjudicated:
        score = _score_values(chosen)
    else:
        score = (_score_values(first) + _score_values(second)) / 2.0
    brackets_ok = bool(chosen.get("brackets_ok", True))
    return {
        "label": label,
        "status": "scored",
        "score": score,
        "errors": int(chosen.get("errors", 0)),
        "findings": list(chosen.get("findings") or []),
        "brackets_ok": brackets_ok,
        "adjudicated": adjudicated,
    }
