from __future__ import annotations

from collections.abc import Callable
import logging
import os
from pathlib import Path
import re
import threading
from typing import Any, TypeVar

from pydantic import BaseModel
import yaml

from dich_truyen_agent.models import (
    BookGlossary,
    BookMetadata,
    GlossaryTerm,
    GlossaryContext,
    GlossaryContextTerm,
    GlossaryConflict,
    GlossaryConflictReport,
    OperationResult,
    OperationStatus,
)
from dich_truyen_agent.paths import temp_sibling_path, workspace_paths
from dich_truyen_agent.storage import (
    _replace_with_retry,
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
)
from dich_truyen_agent.text_norm import EAST_ASIAN_SCRIPT_RE

logger = logging.getLogger(__name__)

ModelT = TypeVar("ModelT", bound=BaseModel)

_CACHE_LOCK = threading.Lock()
_GLOSSARY_CACHE: dict[Path, tuple[tuple[int, int], BookGlossary]] = {}
_CONFLICT_CACHE: dict[Path, tuple[tuple[int, int], GlossaryConflictReport]] = {}


def clear_glossary_caches() -> None:
    """Clear in-memory stat-keyed glossary and conflict caches."""
    with _CACHE_LOCK:
        _GLOSSARY_CACHE.clear()
        _CONFLICT_CACHE.clear()


def _load_cached_yaml_model(
    path: Path,
    model_type: type[ModelT],
    cache: dict[Path, tuple[tuple[int, int], Any]],
    default_factory: Callable[[], ModelT],
    *,
    copy: bool = False,
) -> ModelT:
    resolved = path.resolve()
    if not path.is_file():
        with _CACHE_LOCK:
            cache.pop(resolved, None)
        return default_factory()
    try:
        st = resolved.stat()
    except FileNotFoundError:
        with _CACHE_LOCK:
            cache.pop(resolved, None)
        return default_factory()

    stat_key = (st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        cached = cache.get(resolved)
        if cached is not None and cached[0] == stat_key:
            model = cached[1]
        else:
            model = load_yaml_model(path, model_type)
            cache[resolved] = (stat_key, model)
    return model.model_copy(deep=True) if copy else model


def _update_cached_yaml_model(
    path: Path,
    model: Any,
    cache: dict[Path, tuple[tuple[int, int], Any]],
) -> None:
    resolved = path.resolve()
    try:
        st = resolved.stat()
    except OSError:
        with _CACHE_LOCK:
            cache.pop(resolved, None)
        return
    with _CACHE_LOCK:
        cache[resolved] = (
            (st.st_mtime_ns, st.st_size),
            model.model_copy(deep=True),
        )


def normalize_glossary_translation(value: str) -> str:
    """Normalize glossary translation text for case- and whitespace-insensitive comparison."""
    return " ".join(value.split()).casefold()


def _backfill_glossary_metadata(
    existing: GlossaryTerm,
    proposed: GlossaryTerm,
) -> None:
    """Backfill unset descriptive and pronoun metadata without overwriting existing values."""
    if proposed.note and not existing.note:
        existing.note = proposed.note
    if proposed.narrator_pronoun and not existing.narrator_pronoun:
        existing.narrator_pronoun = proposed.narrator_pronoun
    if proposed.dialogue_pronouns and not existing.dialogue_pronouns:
        existing.dialogue_pronouns = proposed.dialogue_pronouns


def _load_glossary(paths, *, copy: bool = False) -> BookGlossary:
    return _load_cached_yaml_model(
        paths.glossary,
        BookGlossary,
        _GLOSSARY_CACHE,
        lambda: BookGlossary(terms={}),
        copy=copy,
    )


def _load_conflict_report(paths, *, copy: bool = False) -> GlossaryConflictReport:
    return _load_cached_yaml_model(
        paths.glossary_conflicts,
        GlossaryConflictReport,
        _CONFLICT_CACHE,
        lambda: GlossaryConflictReport(conflicts=[]),
        copy=copy,
    )


def _dedupe_preserving_order(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _rejected_aliases_by_term(
    glossary: BookGlossary,
    conflict_report: GlossaryConflictReport,
) -> dict[str, list[str]]:
    aliases: dict[str, list[str]] = {}
    for conflict in conflict_report.conflicts:
        current_term = glossary.terms.get(conflict.term)
        expected_translation = (
            current_term.translation if current_term else conflict.existing_translation
        )
        if conflict.proposed_translation == expected_translation:
            continue
        aliases.setdefault(conflict.term, []).append(conflict.proposed_translation)
    return {
        term: _dedupe_preserving_order(term_aliases)
        for term, term_aliases in aliases.items()
    }


MAX_SESSION_GLOSSARY_TERMS = 120
MAX_OPENING_CHAPTER_GLOSSARY_TERMS = 160

GlossaryBaselineSnapshot = dict[
    str,
    tuple[
        str,
        str,
        bool,
        str | None,
        str | None,
        str | None,
        tuple[str, ...],
    ],
]


def _term_snapshot_value(
    term: GlossaryContextTerm,
) -> tuple[str, str, bool, str | None, str | None, str | None, tuple[str, ...]]:
    return (
        term.translation,
        term.category,
        term.is_canonical,
        term.narrator_pronoun,
        term.dialogue_pronouns,
        term.note,
        tuple(term.rejected_aliases),
    )


def _to_glossary_context_term(
    glossary_term: GlossaryTerm,
    rejected_aliases: list[str],
) -> GlossaryContextTerm:
    return GlossaryContextTerm(
        translation=glossary_term.translation,
        category=glossary_term.category,
        source=glossary_term.source,
        is_canonical=glossary_term.is_canonical,
        note=glossary_term.note,
        narrator_pronoun=glossary_term.narrator_pronoun,
        dialogue_pronouns=glossary_term.dialogue_pronouns,
        rejected_aliases=rejected_aliases,
    )


def glossary_context_path(workspace_root: Path, chapter_id: int) -> Path:
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    return paths.staging / f"chuong-{chapter_id:04d}-glossary-context.yaml"


def session_glossary_context_path(workspace_root: Path, chapter_id: int) -> Path:
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    return paths.staging / f"chuong-{chapter_id:04d}-session-glossary-context.yaml"


def delta_glossary_context_path(workspace_root: Path, chapter_id: int) -> Path:
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    return paths.staging / f"chuong-{chapter_id:04d}-delta-glossary-context.yaml"


def load_rejected_alias_glossary(
    workspace_root: Path,
) -> tuple[BookGlossary, dict[str, list[str]]]:
    """Load glossary and rejected aliases once for batch QA scanning across chapters."""
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    glossary = _load_glossary(paths)
    conflict_report = _load_conflict_report(paths)
    aliases = _rejected_aliases_by_term(glossary, conflict_report)
    alias_glossary = BookGlossary(
        terms={term: glossary.terms[term] for term in aliases if term in glossary.terms}
    )
    return alias_glossary, aliases


def _load_cjk_book_title(workspace_root: Path) -> str | None:
    """Return stripped CJK book title from book.yaml when present and >= 2 chars."""
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    if not paths.book.is_file():
        return None
    try:
        meta = load_yaml_model(paths.book, BookMetadata)
        title = str(meta.title or "").strip()
        if len(title) >= 2 and EAST_ASIAN_SCRIPT_RE.search(title):
            return title
    except Exception:
        return None
    return None


def _strip_leading_book_title_header(raw_text: str, book_title: str | None) -> str:
    """Strip a site-prepended `<BookTitle>  第N章` prefix on line 1 only."""
    if not book_title or not raw_text:
        return raw_text
    return re.sub(rf"^\s*{re.escape(book_title)}\s+(?=第)", "", raw_text, count=1)


def build_chapter_glossary_context(
    workspace_root: Path,
    chapter_id: int,
    raw_text: str,
    *,
    glossary: BookGlossary | None = None,
    conflict_report: GlossaryConflictReport | None = None,
    rejected_aliases: dict[str, list[str]] | None = None,
) -> GlossaryContext:
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    if glossary is None:
        glossary = _load_glossary(paths)
    if rejected_aliases is None:
        if conflict_report is None:
            conflict_report = _load_conflict_report(paths)
        aliases = _rejected_aliases_by_term(glossary, conflict_report)
    else:
        aliases = rejected_aliases

    cjk_book_title = _load_cjk_book_title(workspace_root)
    scan_text = _strip_leading_book_title_header(raw_text, cjk_book_title)
    relevant_terms = {}
    for term, glossary_term in glossary.terms.items():
        if (
            cjk_book_title
            and term.strip() == cjk_book_title
            and not glossary_term.is_canonical
        ):
            continue
        if not glossary_term.is_canonical and EAST_ASIAN_SCRIPT_RE.search(
            str(glossary_term.translation or "")
        ):
            continue
        if term not in scan_text:
            continue
        relevant_terms[term] = _to_glossary_context_term(
            glossary_term, aliases.get(term, [])
        )

    return GlossaryContext(chapter_id=chapter_id, terms=relevant_terms)


def write_chapter_glossary_context(
    workspace_root: Path,
    chapter_id: int,
    raw_path: Path,
) -> Path:
    raw_text = raw_path.read_text(encoding="utf-8")
    context = build_chapter_glossary_context(workspace_root, chapter_id, raw_text)
    context_path = glossary_context_path(workspace_root, chapter_id)
    atomic_write_yaml(context_path, context)
    return context_path


def _write_compact_glossary_context(path: Path, context: GlossaryContext) -> None:
    """Persist GlossaryContext YAML compactly without redundant null/default keys."""
    validated = GlossaryContext.model_validate(context.model_dump(mode="json"))
    raw_payload = validated.model_dump(mode="json")
    compact_terms: dict[str, dict] = {}
    for term, entry in raw_payload.get("terms", {}).items():
        compact_terms[term] = {
            k: v
            for k, v in entry.items()
            if k != "source"
            and v is not None
            and v != []
            and not (k == "is_canonical" and v is False)
        }
    compact_payload = {
        "schema_version": raw_payload["schema_version"],
        "chapter_id": raw_payload["chapter_id"],
        "terms": compact_terms,
    }
    serialized = yaml.safe_dump(
        compact_payload,
        allow_unicode=True,
        sort_keys=False,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = temp_sibling_path(path)
    with temp_path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(serialized)
        stream.flush()
        os.fsync(stream.fileno())
    load_yaml_model(temp_path, GlossaryContext)
    _replace_with_retry(temp_path, path)


def write_session_glossary_context(
    workspace_root: Path,
    chapter_id: int,
    window_raw_paths: list[Path],
    *,
    max_terms: int = MAX_SESSION_GLOSSARY_TERMS,
    max_opening_terms: int = 0,
) -> tuple[Path, GlossaryBaselineSnapshot, int]:
    """Write tiered Turn-1 session glossary across upcoming chapters and return baseline snapshot."""
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    glossary = _load_glossary(paths)
    conflict_report = _load_conflict_report(paths)
    aliases = _rejected_aliases_by_term(glossary, conflict_report)

    window_texts = [
        p.read_text(encoding="utf-8") if p.is_file() else "" for p in window_raw_paths
    ]
    first_text = window_texts[0] if window_texts else ""

    selected_terms: dict[str, GlossaryContextTerm] = {}
    opening_candidates: list[
        tuple[tuple[int, int, int, int, int], str, GlossaryTerm, list[str]]
    ] = []
    later_candidates: list[tuple[tuple[int, int, int], str, GlossaryTerm]] = []

    for term, g_term in glossary.terms.items():
        if term in first_text:
            term_aliases = aliases.get(term, [])
            open_score = (
                1 if g_term.is_canonical else 0,
                1 if term_aliases else 0,
                1 if g_term.category == "character" else 0,
                first_text.count(term),
                len(term),
            )
            opening_candidates.append((open_score, term, g_term, term_aliases))
            continue
        freq = sum(1 for txt in window_texts[1:] if term in txt)
        if freq <= 0:
            continue
        score = (
            1 if g_term.is_canonical else 0,
            1 if g_term.category == "character" else 0,
            freq,
        )
        later_candidates.append((score, term, g_term))

    if max_opening_terms > 0 and len(opening_candidates) > max_opening_terms:
        opening_candidates.sort(
            key=lambda item: (
                -item[0][0],
                -item[0][1],
                -item[0][2],
                -item[0][3],
                -item[0][4],
                item[1],
            )
        )
        opening_candidates = opening_candidates[:max_opening_terms]

    for _, term, g_term, term_aliases in opening_candidates:
        selected_terms[term] = _to_glossary_context_term(g_term, term_aliases)

    remaining_slots = max(0, max_terms - len(selected_terms))
    if remaining_slots > 0 and later_candidates:
        later_candidates.sort(
            key=lambda item: (-item[0][0], -item[0][1], -item[0][2], item[1])
        )
        for _, term, g_term in later_candidates[:remaining_slots]:
            selected_terms[term] = _to_glossary_context_term(
                g_term, aliases.get(term, [])
            )

    context = GlossaryContext(chapter_id=chapter_id, terms=selected_terms)
    out_path = session_glossary_context_path(workspace_root, chapter_id)
    _write_compact_glossary_context(out_path, context)
    char_len = len(out_path.read_text(encoding="utf-8"))
    baseline: GlossaryBaselineSnapshot = {
        term: _term_snapshot_value(ctx_term)
        for term, ctx_term in selected_terms.items()
    }
    return out_path, baseline, char_len


def write_delta_glossary_context(
    workspace_root: Path,
    chapter_id: int,
    raw_path: Path,
    baseline: GlossaryBaselineSnapshot,
) -> tuple[Path | None, GlossaryBaselineSnapshot]:
    """Write delta glossary containing only new/updated terms unseen in session baseline."""
    raw_text = raw_path.read_text(encoding="utf-8")
    full_ctx = build_chapter_glossary_context(workspace_root, chapter_id, raw_text)

    updated_baseline = dict(baseline)
    delta_terms: dict[str, GlossaryContextTerm] = {}
    for term, ctx_term in full_ctx.terms.items():
        val = _term_snapshot_value(ctx_term)
        if baseline.get(term) != val:
            delta_terms[term] = ctx_term
            updated_baseline[term] = val

    if not delta_terms:
        return None, updated_baseline

    out_path = delta_glossary_context_path(workspace_root, chapter_id)
    _write_compact_glossary_context(
        out_path, GlossaryContext(chapter_id=chapter_id, terms=delta_terms)
    )
    return out_path, updated_baseline


def append_glossary_conflicts(
    workspace_root: Path,
    conflicts: list[GlossaryConflict],
) -> None:
    if not conflicts:
        return

    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    conflict_report = _load_conflict_report(paths, copy=True)
    existing_keys = {
        (
            conflict.term,
            conflict.existing_translation,
            conflict.proposed_translation,
            conflict.proposed_source,
            conflict.chapter_id,
        )
        for conflict in conflict_report.conflicts
    }
    for conflict in conflicts:
        key = (
            conflict.term,
            conflict.existing_translation,
            conflict.proposed_translation,
            conflict.proposed_source,
            conflict.chapter_id,
        )
        if key in existing_keys:
            continue
        conflict_report.conflicts.append(conflict)
        existing_keys.add(key)

    atomic_write_yaml(paths.glossary_conflicts, conflict_report)
    _update_cached_yaml_model(
        paths.glossary_conflicts, conflict_report, _CONFLICT_CACHE
    )


def _find_phrase_lines(staged_text: str, phrase: str) -> list[dict[str, Any]]:
    """Find 1-based line matches for phrase via exact substring or regex fallback."""
    if not phrase:
        return []
    lines = staged_text.splitlines()
    exact_matches = [
        {"line": idx, "text": line}
        for idx, line in enumerate(lines, start=1)
        if phrase in line
    ]
    if exact_matches:
        return exact_matches
    pattern = re.compile(rf"(?<!\w){re.escape(phrase)}(?!\w)", re.IGNORECASE)
    return [
        {"line": idx, "text": line}
        for idx, line in enumerate(lines, start=1)
        if pattern.search(line)
    ]


def find_proposal_conflicts(
    workspace_root: Path,
    chapter_id: int,
    proposals: dict[str, GlossaryTerm],
    *,
    glossary: BookGlossary | None = None,
) -> list[GlossaryConflict]:
    if glossary is None:
        paths = workspace_paths(workspace_root.parent, workspace_root.name)
        glossary = _load_glossary(paths)
    conflicts = []
    for term, proposed_term in proposals.items():
        existing_term = glossary.terms.get(term)
        if existing_term is None or (
            normalize_glossary_translation(existing_term.translation)
            == normalize_glossary_translation(proposed_term.translation)
        ):
            continue
        conflicts.append(
            GlossaryConflict(
                term=term,
                existing_translation=existing_term.translation,
                existing_source=existing_term.source,
                proposed_translation=proposed_term.translation,
                proposed_source=f"chapter_{chapter_id}_proposal",
                chapter_id=chapter_id,
            )
        )
    return conflicts


def find_rejected_alias_usages(
    context: GlossaryContext,
    text: str,
) -> list[dict[str, str]]:
    usages = []
    for term, context_term in context.terms.items():
        for alias in context_term.rejected_aliases:
            if not alias or alias == context_term.translation:
                continue
            pattern = re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)")
            if not pattern.search(text):
                continue
            usages.append(
                {
                    "term": term,
                    "expected_translation": context_term.translation,
                    "rejected_alias": alias,
                }
            )
    return usages


def validate_staged_glossary_consistency(
    workspace_root: Path,
    chapter_id: int,
    proposals: dict[str, GlossaryTerm],
    staged_text: str,
    raw_path: Path,
    *,
    glossary: BookGlossary | None = None,
    conflict_report: GlossaryConflictReport | None = None,
    rejected_aliases: dict[str, list[str]] | None = None,
) -> OperationResult:
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    has_overrides = (
        glossary is not None
        or conflict_report is not None
        or rejected_aliases is not None
    )
    if glossary is None:
        glossary = _load_glossary(paths)

    proposal_conflicts = find_proposal_conflicts(
        workspace_root,
        chapter_id,
        proposals,
        glossary=glossary,
    )

    context_path = glossary_context_path(workspace_root, chapter_id)
    if context_path.is_file() and not has_overrides:
        context = load_yaml_model(context_path, GlossaryContext)
    else:
        context = build_chapter_glossary_context(
            workspace_root,
            chapter_id,
            raw_path.read_text(encoding="utf-8"),
            glossary=glossary,
            conflict_report=conflict_report,
            rejected_aliases=rejected_aliases,
        )

    alias_usages = find_rejected_alias_usages(context, staged_text)
    if not proposal_conflicts and not alias_usages:
        return OperationResult(
            status=OperationStatus.OK,
            reason="staged glossary consistency validated",
        )

    proposal_conflict_items = []
    for conflict in proposal_conflicts:
        matches = _find_phrase_lines(staged_text, conflict.proposed_translation)
        proposal_conflict_items.append(
            {
                "term": conflict.term,
                "existing_translation": conflict.existing_translation,
                "existing_source": conflict.existing_source,
                "proposed_translation": conflict.proposed_translation,
                "lines": [match["line"] for match in matches],
                "matches": matches,
            }
        )

    rejected_alias_items = []
    for usage in alias_usages:
        matches = _find_phrase_lines(staged_text, usage["rejected_alias"])
        rejected_alias_items.append(
            {
                "term": usage["term"],
                "expected_translation": usage["expected_translation"],
                "rejected_alias": usage["rejected_alias"],
                "lines": [match["line"] for match in matches],
                "matches": matches,
            }
        )

    if proposal_conflicts and alias_usages:
        error_kind = "glossary_and_alias"
        first_c = proposal_conflicts[0]
        first_a = alias_usages[0]
        reason = (
            "glossary consistency blocked: proposal for "
            f"'{first_c.term}' uses '{first_c.proposed_translation}', but glossary "
            f"requires '{first_c.existing_translation}'; also rejected glossary alias "
            f"'{first_a['rejected_alias']}' used for '{first_a['term']}', expected "
            f"'{first_a['expected_translation']}'"
        )
    elif proposal_conflicts:
        error_kind = "glossary_proposal_conflict"
        first_c = proposal_conflicts[0]
        reason = (
            "glossary consistency blocked: proposal for "
            f"'{first_c.term}' uses '{first_c.proposed_translation}', but glossary "
            f"requires '{first_c.existing_translation}'"
        )
    else:
        error_kind = "rejected_alias"
        first_a = alias_usages[0]
        reason = (
            "glossary consistency blocked: rejected glossary alias "
            f"'{first_a['rejected_alias']}' used for '{first_a['term']}', expected "
            f"'{first_a['expected_translation']}'"
        )

    return OperationResult(
        status=OperationStatus.BLOCKED,
        reason=reason,
        report_paths=(
            [str(context_path)] if (alias_usages and context_path.is_file()) else []
        ),
        data={
            "error_kind": error_kind,
            "proposal_conflicts": proposal_conflict_items,
            "rejected_alias_usages": rejected_alias_items,
        },
    )


def _normalize_optional_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def reconcile_staged_proposals_yaml(
    staged_yaml_path: Path,
    workspace_root: Path,
) -> bool:
    """Reconcile staged proposal YAML against canonical glossary terms."""
    if not staged_yaml_path.is_file():
        return False
    try:
        loaded = yaml.safe_load(staged_yaml_path.read_text(encoding="utf-8"))
    except Exception:
        return False

    if loaded is None:
        staged_yaml_path.unlink(missing_ok=True)
        return True
    if not isinstance(loaded, dict):
        return False
    if not loaded:
        staged_yaml_path.unlink(missing_ok=True)
        return True

    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    glossary = _load_glossary(paths)

    reconciled: dict[str, Any] = {}
    for term, raw_entry in loaded.items():
        existing = glossary.terms.get(term)
        if existing is None:
            reconciled[term] = raw_entry
            continue
        if not isinstance(raw_entry, dict):
            continue

        raw_note = raw_entry.get("note")
        new_note = (
            raw_note.strip()
            if (not existing.note and isinstance(raw_note, str) and raw_note.strip())
            else None
        )
        new_narrator = (
            _normalize_optional_str(
                raw_entry.get("narrator_pronoun") or raw_entry.get("pronoun")
            )
            if not existing.narrator_pronoun
            else None
        )
        new_dialogue = (
            _normalize_optional_str(
                raw_entry.get("dialogue_pronouns") or raw_entry.get("address")
            )
            if not existing.dialogue_pronouns
            else None
        )

        if not (new_note or new_narrator or new_dialogue):
            continue

        cleaned_entry: dict[str, Any] = {
            "translation": existing.translation,
            "category": existing.category,
        }
        if new_note:
            cleaned_entry["note"] = new_note
        if new_narrator:
            cleaned_entry["narrator_pronoun"] = new_narrator
        if new_dialogue:
            cleaned_entry["dialogue_pronouns"] = new_dialogue
        reconciled[term] = cleaned_entry

    if reconciled == loaded:
        return False

    if not reconciled:
        staged_yaml_path.unlink(missing_ok=True)
        return True

    serialized = yaml.safe_dump(
        reconciled,
        allow_unicode=True,
        sort_keys=False,
    )
    atomic_write_text(staged_yaml_path, serialized)
    return True


def initialize_glossary_file(
    workspace_root: Path, terms: dict[str, dict]
) -> OperationResult:
    """Validate and write the BookGlossary to glossary.yaml atomically."""
    try:
        paths = workspace_paths(workspace_root.parent, workspace_root.name)

        glossary_terms = {}
        for term, data in terms.items():
            glossary_term = GlossaryTerm(
                translation=data.get("translation", ""),
                category=data.get("category", "other"),
                source="initial_generation",
                is_canonical=False,
                note=data.get("note"),
                narrator_pronoun=data.get("narrator_pronoun") or data.get("pronoun"),
                dialogue_pronouns=data.get("dialogue_pronouns") or data.get("address"),
            )
            glossary_terms[term] = glossary_term

        glossary = BookGlossary(terms=glossary_terms)
        atomic_write_yaml(paths.glossary, glossary)
        _update_cached_yaml_model(paths.glossary, glossary, _GLOSSARY_CACHE)

        return OperationResult(
            status=OperationStatus.OK,
            reason="Glossary initialized successfully",
            report_paths=[str(paths.glossary)],
        )
    except Exception as error:
        logger.exception("Failed to initialize glossary file")
        return OperationResult(
            status=OperationStatus.ERROR,
            reason=f"Failed to initialize glossary: {error}",
        )


def prepare_glossary_merge(
    workspace_root: Path,
    chapter_id: int,
    proposals: dict[str, GlossaryTerm],
) -> tuple[BookGlossary, GlossaryConflictReport | None]:
    """Compute the merged glossary and conflict report without writing files."""
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    glossary = _load_glossary(paths, copy=True)
    conflict_report = _load_conflict_report(paths, copy=True)

    cjk_book_title = _load_cjk_book_title(workspace_root)
    conflicts_changed = False
    for term, proposed_term in proposals.items():
        if cjk_book_title and term.strip() == cjk_book_title:
            existing_match = glossary.terms.get(term)
            if existing_match is None or not existing_match.is_canonical:
                continue
        if EAST_ASIAN_SCRIPT_RE.search(str(proposed_term.translation or "")):
            continue
        if term not in glossary.terms:
            proposed_term.source = f"chapter_{chapter_id}_proposal"
            proposed_term.is_canonical = False
            glossary.terms[term] = proposed_term
        else:
            existing_term = glossary.terms[term]
            if normalize_glossary_translation(
                existing_term.translation
            ) == normalize_glossary_translation(proposed_term.translation):
                _backfill_glossary_metadata(existing_term, proposed_term)
            else:
                conflict = GlossaryConflict(
                    term=term,
                    existing_translation=existing_term.translation,
                    existing_source=existing_term.source,
                    proposed_translation=proposed_term.translation,
                    proposed_source=f"chapter_{chapter_id}_proposal",
                    chapter_id=chapter_id,
                )
                conflict_report.conflicts.append(conflict)
                conflicts_changed = True

    return glossary, (
        conflict_report
        if (conflicts_changed or paths.glossary_conflicts.is_file())
        else None
    )


def merge_glossary_proposals(
    workspace_root: Path,
    chapter_id: int,
    proposals: dict[str, GlossaryTerm],
) -> OperationResult:
    """Merge chapter proposals into glossary.yaml, creating snapshots and logging conflicts."""
    try:
        paths = workspace_paths(workspace_root.parent, workspace_root.name)

        # 1. Load existing BookGlossary or initialize a new one
        glossary = _load_glossary(paths, copy=True)

        # 2. Automatically create snapshot backup prior to merge
        snapshot_filename = f"chapter-{chapter_id:04d}.yaml"
        snapshot_path = paths.glossary_snapshots / snapshot_filename
        atomic_write_yaml(snapshot_path, glossary)

        # 3. Load or initialize GlossaryConflictReport
        conflict_report = _load_conflict_report(paths, copy=True)

        # 4. Process proposals
        new_terms_count = 0
        conflicts_count = 0

        for term, proposed_term in proposals.items():
            if term not in glossary.terms:
                # Brand new term
                proposed_term.source = f"chapter_{chapter_id}_proposal"
                proposed_term.is_canonical = False
                glossary.terms[term] = proposed_term
                new_terms_count += 1
            else:
                existing_term = glossary.terms[term]
                if normalize_glossary_translation(
                    existing_term.translation
                ) == normalize_glossary_translation(proposed_term.translation):
                    # Duplicate identical term - preserve canonical text while backfilling missing metadata
                    _backfill_glossary_metadata(existing_term, proposed_term)
                else:
                    # Mismatching translation! Preserved existing (prioritizing is_canonical)
                    # Create conflict record
                    conflict = GlossaryConflict(
                        term=term,
                        existing_translation=existing_term.translation,
                        existing_source=existing_term.source,
                        proposed_translation=proposed_term.translation,
                        proposed_source=f"chapter_{chapter_id}_proposal",
                        chapter_id=chapter_id,
                    )
                    conflict_report.conflicts.append(conflict)
                    conflicts_count += 1

                    # Print warning to console
                    logger.warning(
                        f"Glossary conflict for '{term}': existing '{existing_term.translation}' ({existing_term.source}) "
                        f"mismatches proposed '{proposed_term.translation}' (chapter_{chapter_id}_proposal). "
                        f"Preserving existing translation."
                    )

        # 5. Write updated glossary and conflict report atomically
        atomic_write_yaml(paths.glossary, glossary)
        _update_cached_yaml_model(paths.glossary, glossary, _GLOSSARY_CACHE)
        if conflict_report.conflicts:
            atomic_write_yaml(paths.glossary_conflicts, conflict_report)
            _update_cached_yaml_model(
                paths.glossary_conflicts, conflict_report, _CONFLICT_CACHE
            )

        reason = f"Merged glossary proposals for chapter {chapter_id}: added {new_terms_count} terms, recorded {conflicts_count} conflicts."

        return OperationResult(
            status=OperationStatus.OK,
            reason=reason,
            report_paths=[str(paths.glossary_conflicts)]
            if conflict_report.conflicts
            else [],
        )
    except Exception as error:
        logger.exception("Failed to merge glossary proposals")
        return OperationResult(
            status=OperationStatus.ERROR,
            reason=f"Failed to merge glossary: {error}",
        )


def lock_glossary_term(workspace_root: Path, term: str) -> OperationResult:
    """Manually lock a glossary term, setting is_canonical=True and source=manual."""
    try:
        paths = workspace_paths(workspace_root.parent, workspace_root.name)
        if not paths.glossary.is_file():
            return OperationResult(
                status=OperationStatus.ERROR,
                reason="Glossary file does not exist. Initialize glossary first.",
            )

        glossary = _load_glossary(paths, copy=True)
        if term not in glossary.terms:
            return OperationResult(
                status=OperationStatus.ERROR,
                reason=f"Term '{term}' does not exist in glossary.",
            )

        glossary.terms[term].is_canonical = True
        glossary.terms[term].source = "manual"
        atomic_write_yaml(paths.glossary, glossary)
        _update_cached_yaml_model(paths.glossary, glossary, _GLOSSARY_CACHE)

        return OperationResult(
            status=OperationStatus.OK,
            reason=f"Term '{term}' successfully locked as canonical.",
            report_paths=[str(paths.glossary)],
        )
    except Exception as error:
        logger.exception("Failed to lock glossary term")
        return OperationResult(
            status=OperationStatus.ERROR,
            reason=f"Failed to lock term: {error}",
        )
