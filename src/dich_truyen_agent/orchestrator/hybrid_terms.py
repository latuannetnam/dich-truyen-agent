"""Occurrence evidence for a source/target region using a chapter glossary snapshot."""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field

import jieba.posseg as pseg

from dich_truyen_agent.glossary import find_rejected_alias_usages
from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
from dich_truyen_agent.orchestrator.hybrid_quality import (
    _PROPER_NOUN_POS,
    expected_term_forms,
    fold_vietnamese_iy,
)


@dataclass
class TermCount:
    n_src: int = 0
    n_expected: int = 0
    n_rejected: int = 0
    source_spans: list[tuple[int, int]] = field(default_factory=list)
    target_lines: list[int] = field(default_factory=list)
    ambiguous: bool = False


def _fold(text: str) -> str:
    return fold_vietnamese_iy(unicodedata.normalize("NFC", text).casefold())


def _accepted_forms(term: GlossaryContextTerm) -> set[str]:
    forms = expected_term_forms(
        term.translation.strip(), allow_classifier=term.category == "location"
    )
    return {_fold(form) for form in forms if form}


def _pattern(forms, *, bounded: bool) -> re.Pattern[str]:
    alternatives = "|".join(
        re.escape(s) for s in sorted(forms, key=lambda s: (-len(s), s))
    )
    return re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)" if bounded else alternatives)


def _source_counts(raw: str, ctx: GlossaryContext) -> dict[str, TermCount]:
    keys = []
    proper = None
    for key, term in ctx.terms.items():
        if not key or key not in raw:
            continue
        if not term.is_canonical and term.category != "character":
            if len(key) < 2 or term.category == "other":
                continue
            if len(key) == 2:
                if proper is None:
                    proper = {
                        pair.word
                        for pair in pseg.cut(raw)
                        if pair.flag in _PROPER_NOUN_POS
                    }
                if key not in proper:
                    continue
        keys.append(key)
    rows = {}
    if keys:
        for match in _pattern(keys, bounded=False).finditer(raw):
            row = rows.setdefault(match.group(), TermCount())
            row.source_spans.append(match.span())
            row.n_src += 1
    return rows


def count_terms(raw: str, vi: str, ctx: GlossaryContext) -> dict[str, TermCount]:
    """Count one aligned region. Pass the chapter snapshot even for a single chunk."""
    rows = _source_counts(raw, ctx)
    if not rows:
        return rows
    owners = defaultdict(set)
    for key, term in ctx.terms.items():
        for form in _accepted_forms(term):
            owners[form].add((key, "expected"))
        for alias in term.rejected_aliases:
            if alias.strip() and alias != term.translation:
                owners[_fold(alias.strip())].add((key, "rejected"))

    for candidates in owners.values():
        expected_keys = {key for key, role in candidates if role == "expected"}
        if len(expected_keys) > 1:
            for key in expected_keys & rows.keys():
                rows[key].ambiguous = True
    if not owners:
        return rows
    pattern = _pattern(owners, bounded=True)
    for line_number, line in enumerate(vi.splitlines(), 1):
        for match in pattern.finditer(_fold(line)):
            candidates = owners[match.group()]
            for key, role in candidates:
                if key not in rows:
                    continue
                row = rows[key]
                row.target_lines.append(line_number)
                if len(candidates) > 1:
                    row.ambiguous = True
                elif role == "expected":
                    row.n_expected += 1
                else:
                    row.n_rejected += 1
    return rows


def _collision_candidates(chapter_ctx: GlossaryContext):
    names = defaultdict(list)
    for key, term in chapter_ctx.terms.items():
        for form in _accepted_forms(term):
            names[form].append(key)
    for key, term in chapter_ctx.terms.items():
        for alias in sorted(set(term.rejected_aliases)):
            if not alias or alias == term.translation:
                continue
            for owner in names.get(_fold(alias), ()):
                if owner != key:
                    yield key, owner, alias


def alias_collisions(
    chapter_ctx: GlossaryContext, vi: str
) -> list[tuple[str, str, str]]:
    """Collisions caught by the case-sensitive promotion gate."""
    hard = {
        (usage["term"], usage["rejected_alias"])
        for usage in find_rejected_alias_usages(chapter_ctx, vi)
    }
    return [c for c in _collision_candidates(chapter_ctx) if (c[0], c[2]) in hard]


def review_alias_collisions(
    chapter_ctx: GlossaryContext, vi: str
) -> list[tuple[str, str, str]]:
    """Fold-only collisions that preclude automatic repair and require review."""
    hard = set(alias_collisions(chapter_ctx, vi))
    folded = _fold(vi)
    return [
        c
        for c in _collision_candidates(chapter_ctx)
        if c not in hard and _pattern([_fold(c[2])], bounded=True).search(folded)
    ]
