"""Atomic, line-scoped repairs for balanced translation."""

from collections import Counter
import json
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .hybrid_policy import Finding, QualityDecision

MAX_REPAIR_LINES = 15


def format_finding_detail(finding: "Finding") -> str:
    ev = finding.evidence
    if finding.code == "modern_pronoun" and ev.get("phrase"):
        return f"modern_pronoun:{ev['phrase']}"
    if finding.code == "rejected_alias" and ev.get("rejected_alias"):
        expected = ev.get("expected_translation") or ev.get("expected")
        if expected:
            return f"rejected_alias:{ev['rejected_alias']}=>{expected}"
        return f"rejected_alias:{ev['rejected_alias']}"
    if finding.code == "cjk_residue" and ev.get("character"):
        return f"cjk_residue:{ev['character']}"
    return finding.code


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def validate_patches(
    payload: str, allowed: set[int], *, cut: bool
) -> dict[int, str] | None:
    if (
        cut
        or len(allowed) > MAX_REPAIR_LINES
        or any(type(i) is not int or i < 1 for i in allowed)
    ):
        return None
    try:
        data = json.loads(payload, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError, TypeError):
        return None
    if (
        not isinstance(data, dict)
        or data.keys() != {"patches"}
        or not isinstance(data["patches"], list)
    ):
        return None
    result = {}
    for patch in data["patches"]:
        if not isinstance(patch, dict) or patch.keys() != {"line", "text"}:
            return None
        i, text = patch["line"], patch["text"]
        if type(i) is not int or i not in allowed or i in result:
            return None
        if (
            not isinstance(text, str)
            or not text.strip()
            or re.search(r"[\x00-\x08\x0a-\x1f\x85\u2028\u2029\ud800-\udfff]", text)
        ):
            return None
        result[i] = text.strip()
    return result


def repair_targets(decision: "QualityDecision", lines: list[str]) -> list[dict]:
    """Only explicitly located repair findings authorize edits."""
    if decision.action != "repair":
        return []
    reasons = {}
    for f in decision.findings:
        if f.action != "repair":
            continue
        i = f.target_line
        if type(i) is not int or not 1 <= i <= len(lines):
            return []
        reasons.setdefault(i, set()).add(format_finding_detail(f))
    if len(reasons) > MAX_REPAIR_LINES:
        return []
    return [
        dict(
            line=i,
            text=lines[i - 1],
            before=lines[i - 2] if i > 1 else "",
            after=lines[i] if i < len(lines) else "",
            reason=";".join(sorted(codes)),
        )
        for i, codes in sorted(reasons.items())
    ]


def accept_edit(
    before: "QualityDecision", after: "QualityDecision", targets: set[str]
) -> bool:
    """A partial improvement may survive, but a moved failure is a new failure."""

    def counts(decision, predicate):
        return Counter(
            (
                f.code,
                f.target_line,
                f.source_spans,
                f.evidence.get("term"),
                f.evidence.get("rejected_alias"),
            )
            for f in decision.findings
            if predicate(f)
        )

    def target(f):
        return f.code in targets

    def protected(f):
        return f.severity == "FAIL" or f.code in {
            "missing_terminal_punctuation",
            "unbalanced_quotes",
            "suspected_alias",
            "folded_alias_collision",
        }

    return (
        counts(after, target) < counts(before, target)
        and counts(after, protected) <= counts(before, protected)
        and before.line_count == after.line_count
        and before.divider_lines == after.divider_lines
        and Counter(before.correct_names) <= Counter(after.correct_names)
    )


def stable_defect_id(code: str, source_ids: list[str] | tuple[str, ...]) -> str:
    """Build a stable defect identity independent of target line offset shifts."""
    ordered = ",".join(sorted({str(s).strip() for s in source_ids if str(s).strip()}))
    return f"{str(code).strip()}:{ordered or 'global'}"
