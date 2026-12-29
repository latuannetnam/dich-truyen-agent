from __future__ import annotations

from pathlib import Path
import re

from dich_truyen_agent.crawler import validate_discovered_catalog
from dich_truyen_agent.models import (
    ApprovalScope,
    BookMetadata,
    BookState,
    ChapterCatalog,
    CrawlProfile,
    CrawlReport,
    CrawlSettings,
    StageStatus,
)
from dich_truyen_agent.paths import validate_workspace_relative_path, workspace_paths
from dich_truyen_agent.scope import load_source_scope, validate_scope_catalog
from dich_truyen_agent.storage import load_yaml_model

_HTML_TAG_RESIDUE_RE = re.compile(
    r"<\s*(?:!DOCTYPE|!--|/?[A-Za-z][A-Za-z0-9:-]*(?:\s[^<>]{0,200})?/?)\s*>"
)


def _is_catalog_ordinal_note(message: str) -> bool:
    """Return True for non-blocking catalog ordinal quirks."""
    return (
        message.startswith("duplicate chapter ordinal:")
        or message.startswith("clear numeric chapter gaps")
        or message.startswith("merged chapter ordinals covered:")
        or message == "chapter ordinals are not strictly increasing"
        or message.endswith("chapters do not have parsed ordinals")
    )


def _route_catalog_warnings(
    raw_warnings: list[str],
    warnings: list[str],
    catalog_notes: list[str],
) -> None:
    """Route non-blocking ordinal quirks into catalog_notes and keep real warnings."""
    for warning in raw_warnings:
        target = catalog_notes if _is_catalog_ordinal_note(warning) else warnings
        if warning not in target:
            target.append(warning)


def build_crawl_report(
    workspace_root: Path,
    active_profile: CrawlProfile,
    settings: CrawlSettings,
) -> CrawlReport:
    """Audit workspace crawl results and build a structured CrawlReport."""
    workspace_root = Path(workspace_root).resolve()
    paths = workspace_paths(workspace_root.parent, workspace_root.name)

    # 1. Load catalog and state
    catalog = load_yaml_model(paths.chapters, ChapterCatalog)
    state = load_yaml_model(paths.state, BookState)

    book_metadata: BookMetadata | None = None
    if paths.book.is_file():
        try:
            book_metadata = load_yaml_model(paths.book, BookMetadata)
        except Exception:
            book_metadata = None

    source_discovered_count: int | None = None
    scope_summary: str | None = None
    blockers = []
    warnings = []
    catalog_notes: list[str] = []

    if book_metadata is not None and book_metadata.scope_managed:
        if not paths.source_scope.is_file():
            blockers.append(
                f"scope-managed workspace missing source scope record: {paths.source_scope}"
            )
        else:
            try:
                scope_record = load_source_scope(paths.source_scope)
                scope_val = validate_scope_catalog(scope_record, catalog)
                if not scope_val.is_valid:
                    blockers.append(f"scope validation failed: {scope_val.reason}")

                full_source_val = validate_discovered_catalog(
                    scope_record.entries,
                    selected_limit=(
                        scope_record.selected_count
                        if scope_record.mode == "prefix"
                        else None
                    ),
                )
                for b in full_source_val.get("blockers", []):
                    if b not in blockers:
                        blockers.append(f"source catalog blocker: {b}")
                _route_catalog_warnings(
                    full_source_val.get("warnings", []),
                    warnings,
                    catalog_notes,
                )

                source_discovered_count = scope_record.source_count
                if scope_record.mode == "prefix":
                    scope_summary = f"prefix {scope_record.selected_count} of {scope_record.source_count}"
                else:
                    scope_summary = f"full {scope_record.source_count} chapters"
            except Exception as e:
                blockers.append(f"failed to load or validate source scope: {e}")

    # Determine scope
    max_chapters = settings.max_chapters
    target_chapters = catalog.chapters
    if max_chapters > 0:
        target_chapters = catalog.chapters[:max_chapters]

    discovered_count = len(catalog.chapters)
    selected_count = len(target_chapters)

    # Process counts and status from state
    state_by_id = {c.chapter_id: c for c in state.chapters}

    completed_count = 0
    failed_count = 0

    chapter_lengths = {}
    residue_findings = {}
    excerpts = {}

    if discovered_count == 0:
        blockers.append("catalog contains no discovered chapters")

    # Catalog validation checks
    discovered_chapters = []
    # Rebuild discovered chapters mock list for validation
    from urllib.parse import urlparse
    from dich_truyen_agent.crawler import parse_chapter_ordinal, DiscoveredChapter

    for c in catalog.chapters:
        parsed = urlparse(c.source_url)
        source_id = parsed.path.strip("/")
        if not source_id:
            source_id = c.source_url

        discovered_chapters.append(
            DiscoveredChapter(
                position=c.chapter_id,
                source_id=source_id,
                source_url=c.source_url,
                original_title=c.original_title,
                parsed_ordinal=parse_chapter_ordinal(c.original_title),
            )
        )

    cat_val = validate_discovered_catalog(discovered_chapters)
    blockers.extend(cat_val["blockers"])
    _route_catalog_warnings(cat_val["warnings"], warnings, catalog_notes)

    # 2. Check each target chapter's status and raw file
    for tc in target_chapters:
        c_state = state_by_id.get(tc.chapter_id)
        if not c_state:
            blockers.append(f"Chapter {tc.chapter_id} is missing state record")
            continue

        raw_stage = c_state.raw
        if raw_stage.status is StageStatus.COMPLETED:
            completed_count += 1
            if not raw_stage.canonical_path:
                blockers.append(
                    f"Chapter {tc.chapter_id} is marked complete but missing canonical path"
                )
                continue

            try:
                raw_file = validate_workspace_relative_path(
                    paths.root, raw_stage.canonical_path
                )
            except Exception as e:
                blockers.append(
                    f"Chapter {tc.chapter_id} canonical path is invalid: {e}"
                )
                continue

            if not raw_file.is_file():
                blockers.append(
                    f"Chapter {tc.chapter_id} raw file is missing: {raw_stage.canonical_path}"
                )
                continue

            try:
                text = raw_file.read_text(encoding="utf-8")
            except Exception as e:
                blockers.append(f"Chapter {tc.chapter_id} raw file is unreadable: {e}")
                continue

            char_len = len(text)
            chapter_lengths[str(tc.chapter_id)] = char_len

            fffd_count = text.count("\ufffd")
            if fffd_count > 20 and (fffd_count / max(1, char_len)) > 0.01:
                blockers.append(
                    f"Chapter {tc.chapter_id} contains garbled encoding ({fffd_count} replacement characters)"
                )

            # Check for suspicious residue (HTML tags, script leftovers, cloudflare garbage)
            residue = []
            if _HTML_TAG_RESIDUE_RE.search(text):
                residue.append("html_tags")
            if "javascript" in text.lower() or "console.log" in text.lower():
                residue.append("script_residue")
            if "cloudflare" in text.lower():
                residue.append("cloudflare_markers")

            if residue:
                residue_findings[str(tc.chapter_id)] = residue
                warnings.append(
                    f"Chapter {tc.chapter_id} contains potential residue: {residue}"
                )

            if char_len == 0:
                blockers.append(f"Chapter {tc.chapter_id} raw file is empty")
            elif char_len < 300:
                if (
                    char_len >= active_profile.validation.min_chapter_characters
                    and not residue
                ):
                    catalog_notes.append(
                        f"Chapter {tc.chapter_id} short author note ({char_len} chars)"
                    )
                else:
                    warnings.append(
                        f"Chapter {tc.chapter_id} raw body is unusually short ({char_len} chars)"
                    )

        elif raw_stage.status is StageStatus.ERROR:
            failed_count += 1
            blockers.append(f"Chapter {tc.chapter_id} crawl failed: {raw_stage.error}")
        else:
            blockers.append(f"Chapter {tc.chapter_id} download is pending")

    # 3. Excerpts Generation (beginning, middle, end)
    completed_chapters = [
        tc
        for tc in target_chapters
        if state_by_id.get(tc.chapter_id)
        and state_by_id[tc.chapter_id].raw.status is StageStatus.COMPLETED
    ]

    if completed_chapters:
        excerpt_positions = []
        # Beginning
        excerpt_positions.append(completed_chapters[0])
        # Middle
        if len(completed_chapters) > 2:
            excerpt_positions.append(completed_chapters[len(completed_chapters) // 2])
        # End
        if len(completed_chapters) > 1:
            excerpt_positions.append(completed_chapters[-1])

        for tc in excerpt_positions:
            c_state = state_by_id[tc.chapter_id]
            try:
                raw_file = validate_workspace_relative_path(
                    paths.root, c_state.raw.canonical_path or ""
                )
                text = raw_file.read_text(encoding="utf-8")

                # Excerpt sections: beginning, middle, end of the chapter itself
                beg_slice = text[:200].strip()
                mid_start = max(0, len(text) // 2 - 100)
                mid_slice = text[mid_start : mid_start + 200].strip()
                end_slice = text[-200:].strip()

                excerpts[str(tc.chapter_id)] = {
                    "beginning": beg_slice,
                    "middle": mid_slice,
                    "end": end_slice,
                }
            except Exception:
                pass

    # 4. Scope determination
    scope = ApprovalScope.FULL
    if max_chapters > 0 and max_chapters < discovered_count:
        scope = ApprovalScope.PARTIAL

    # Determine profile source location for metadata
    profile_source_str = (
        "local_override"
        if (paths.root / "crawl-profile.yaml").exists()
        else "shared_template"
    )

    return CrawlReport(
        schema_version=1,
        discovered_count=discovered_count,
        selected_count=selected_count,
        completed_count=completed_count,
        failed_count=failed_count,
        max_chapters=max_chapters,
        scope=scope,
        active_profile_source=profile_source_str,
        blockers=blockers,
        warnings=warnings,
        catalog_notes=catalog_notes,
        chapter_lengths=chapter_lengths,
        suspicious_residue_findings=residue_findings,
        excerpts=excerpts,
        source_discovered_count=source_discovered_count,
        scope_summary=scope_summary,
    )


def approval_blockers(report: CrawlReport) -> list[str]:
    """Extract blockers that refuse crawl approval."""
    blockers = list(report.blockers)
    if (
        report.discovered_count == 0
        and "catalog contains no discovered chapters" not in blockers
    ):
        blockers.append("catalog contains no discovered chapters")
    if report.scope != ApprovalScope.FULL:
        blockers.append(
            f"full crawl scope required for approval, got {report.scope.value}"
        )
    if (
        report.selected_count != report.discovered_count
        or report.completed_count != report.discovered_count
    ):
        blockers.append(
            f"incomplete crawl: {report.completed_count}/{report.discovered_count} chapters completed"
        )
    return blockers
