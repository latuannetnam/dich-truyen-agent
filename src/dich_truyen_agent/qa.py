from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import re

from dich_truyen_agent.glossary import (
    build_chapter_glossary_context,
    find_rejected_alias_usages,
    load_rejected_alias_glossary,
)
from dich_truyen_agent.hybrid_warnings import load_quality, load_legacy
from dich_truyen_agent.models import (
    BookState,
    ChapterCatalog,
    GlossaryConflictReport,
    QAFinding,
    QAFindingType,
    QAReport,
    StageStatus,
    TranslationStyle,
)
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import load_yaml_model, sha256_file

logger = logging.getLogger(__name__)

# Compile CJK ideographs and Chinese punctuation / symbols regex
# \u4e00-\u9fff: CJK Unified Ideographs
# \u3000-\u303f: CJK Symbols and Punctuation (e.g. 。, ，, 、; 「, 」)
CJK_REGEX = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")

_MODERN_PRONOUN_MULTI_RE = re.compile(
    r"(?<!\w)(?:anh ấy|cô ấy|chị ấy|cậu ấy|anh ta|cô ta|cậu ta|ông ấy|bà ấy|ông ta|bà ta|em ấy|chúng tôi|bọn tôi|tụi tôi|chúng mình|tụi mình)(?!\w)",
    re.IGNORECASE,
)
_MODERN_PRONOUN_TOI_RE = re.compile(
    r"(?<!\w)(tôi)(?!\w)",
    re.IGNORECASE,
)
_TOI_PREV_EXEMPT_RE = re.compile(r"(?:vôi|thép)\s+$", re.IGNORECASE)
_TOI_NEXT_EXEMPT_RE = re.compile(r"^\s+(?:luyện|tớ|vôi|thép|đòi)(?!\w)", re.IGNORECASE)
_INTRAWORD_CURLY_APOSTROPHE_RE = re.compile(r"(?<=\w)’(?=\w)")
_TERMINAL_WRAPPERS = (
    '"',
    "”",
    "’",
    "'",
    "」",
    "』",
    "》",
    "〉",
    ")",
    "]",
    "}",
    "）",
    "】",
    "〗",
    "〕",
)
_VI_TERMINAL_PUNCT = (".", "!", "?", "…")
_RAW_TERMINAL_PUNCT = (".", "!", "?", "…", "。", "！", "？", "~", "～")


def _strip_terminal_wrappers(text: str) -> str:
    """Strip trailing whitespace and closing quotes/brackets from text."""
    stripped = text.strip()
    while stripped and stripped[-1] in _TERMINAL_WRAPPERS:
        stripped = stripped[:-1].strip()
    return stripped


def _find_archaic_modern_pronoun_hits(vi_text: str) -> list[tuple[int, str, str]]:
    """Detect unambiguous modern Vietnamese pronouns inside archaic chapter prose."""
    hits: list[tuple[int, str, str]] = []
    for line_idx, line in enumerate(vi_text.splitlines()[1:], start=2):
        multi_spans: list[tuple[int, int]] = []
        for match in _MODERN_PRONOUN_MULTI_RE.finditer(line):
            multi_spans.append((match.start(), match.end()))
            start = max(0, match.start() - 15)
            end = min(len(line), match.end() + 15)
            hits.append((line_idx, match.group(0), f"...{line[start:end]}..."))
        for match in _MODERN_PRONOUN_TOI_RE.finditer(line):
            m_start, m_end = match.start(1), match.end(1)
            if any(ms <= m_start and m_end <= me for ms, me in multi_spans):
                continue
            if _TOI_PREV_EXEMPT_RE.search(line[:m_start]):
                continue
            if _TOI_NEXT_EXEMPT_RE.match(line[m_end:]):
                continue
            start = max(0, m_start - 15)
            end = min(len(line), m_end + 15)
            hits.append((line_idx, match.group(1), f"...{line[start:end]}..."))
    return hits


_ARCHAIC_DICTION_HINT_RE = re.compile(
    r"(?<!\w)(?:bất quá|khai mạc|bế mạc|suất tuyển dụng|tuyển dụng|nhân viên|phỏng vấn|hợp đồng lao động|chỉ tiêu tuyển sinh)(?!\w)",
    re.IGNORECASE,
)
_BRACKET_SPAN_RE = re.compile(r"\[[^\]]*\]")


def _find_archaic_diction_hints(vi_text: str) -> list[tuple[int, str]]:
    """Return soft contextual diction hints for archaic tone, ignoring bracketed UI tags."""
    hints: list[tuple[int, str]] = []
    for line_idx, line in enumerate(vi_text.splitlines()[1:], start=2):
        stripped = _BRACKET_SPAN_RE.sub("", line)
        for match in _ARCHAIC_DICTION_HINT_RE.finditer(stripped):
            hints.append((line_idx, match.group(0)))
    return hints


def _quality_error(cid: int, code: str, message: str) -> QAFinding:
    return QAFinding(
        chapter_id=cid,
        finding_type=QAFindingType.STRUCTURAL,
        severity="error",
        message=message,
        details={"code": code},
    )


def _merge_quality(
    root: Path, translations: dict[int, Path], findings: list[QAFinding]
) -> set[int]:
    """Suppress legacy only for chapters with a verified canonical byte digest."""
    try:
        records = load_quality(root)
    except (ValueError, OSError, RuntimeError):
        findings.append(
            _quality_error(
                1,
                "invalid_quality_sidecar",
                "Invalid or unreadable hybrid-quality-warnings.yaml.",
            )
        )
        return set()
    matched = set()
    indexed = {}
    for native in findings:
        details = native.details
        if "code" in details:
            indexed[
                native.chapter_id, details["code"], details.get("target_line"), None
            ] = native

    for cid, record in sorted(records.items()):
        path = translations.get(cid)
        try:
            valid = path is not None and sha256_file(path) == record.sha256
        except OSError:
            valid = False
        if not valid:
            findings.append(
                _quality_error(
                    cid,
                    "stale_quality_record",
                    "Hybrid quality SHA-256 does not match canonical translation.",
                )
            )
            continue
        matched.add(cid)
        for item in record.findings:
            code = item["code"]
            key = cid, code, item.get("target_line"), item.get("source_line")
            existing = indexed.get(key)
            if existing is not None:
                if item["severity"] == "error":
                    existing.severity = "error"
                if "severity" in existing.details:
                    existing.details["severity"] = existing.severity
                    existing.details["count"] = max(
                        item["count"], existing.details["count"]
                    )
                continue
            category = QAFindingType.STYLE
            if code in {
                "name_frequency",
                "folded_alias_collision",
                "suspected_alias",
                "ambiguous_term",
                "glossary_adherence_missing",
            }:
                category = QAFindingType.GLOSSARY
            elif code == "low_length_ratio":
                category = QAFindingType.LENGTH
            elif code in {
                "source_unbalanced_quotes",
                "unbalanced_quotes",
                "missing_terminal_punctuation",
            }:
                category = QAFindingType.STRUCTURAL
            indexed[key] = QAFinding(
                chapter_id=cid,
                finding_type=category,
                severity=item["severity"],
                message=f"Hybrid quality check: {code}.",
                details=item,
            )
            findings.append(indexed[key])
    return matched


def run_qa_check(workspace_root: Path) -> QAReport:
    """Run deterministic read-only QA checks across all translated chapters."""
    workspace_root = workspace_root.resolve()
    paths = workspace_paths(workspace_root.parent, workspace_root.name)

    findings: list[QAFinding] = []
    total_chapters = 0

    # 1. Load catalog and state
    if not paths.chapters.is_file():
        raise FileNotFoundError(f"Missing chapters catalog: {paths.chapters}")
    catalog = load_yaml_model(paths.chapters, ChapterCatalog)

    book_state = None
    if paths.state.is_file():
        book_state = load_yaml_model(paths.state, BookState)
    state_map = {c.chapter_id: c for c in book_state.chapters} if book_state else {}

    style: TranslationStyle | None = None
    if paths.style.is_file():
        try:
            style = load_yaml_model(paths.style, TranslationStyle)
        except Exception:
            style = None

    # 2. Sequential order & gap verification
    chapter_ids = [entry.chapter_id for entry in catalog.chapters]
    if chapter_ids:
        max_id = max(chapter_ids)
        # Expected contiguous sequence starting at 1
        expected_ids = set(range(1, max_id + 1))
        actual_ids = set(chapter_ids)
        missing_ids = expected_ids - actual_ids
        for mid in sorted(missing_ids):
            findings.append(
                QAFinding(
                    chapter_id=mid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="error",
                    message=f"Out-of-order gap: Chapter {mid} is missing from chapters catalog.",
                )
            )

    alias_glossary = None
    preloaded_aliases: dict[str, list[str]] = {}
    glossary_load_error: Exception | None = None
    try:
        alias_glossary, preloaded_aliases = load_rejected_alias_glossary(workspace_root)
    except Exception as e:
        glossary_load_error = e

    # 3. Chapter-by-chapter validation
    for entry in catalog.chapters:
        cid = entry.chapter_id
        total_chapters += 1

        # Resolve paths
        raw_path = paths.raw / entry.raw_filename
        trans_path = paths.translations / entry.translation_filename

        # A. Structural check: translation state
        state_record = state_map.get(cid)
        is_completed = (
            state_record and state_record.translation.status == StageStatus.COMPLETED
        )

        if not is_completed:
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="error",
                    message=f"Chapter {cid} translation state is not completed (status is '{state_record.translation.status if state_record else 'missing'}').",
                )
            )

        # B. Structural check: file existence
        if not trans_path.is_file():
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="error",
                    message=f"Missing translated file: '{entry.translation_filename}' is not found under translations/.",
                )
            )
            continue

        # C. Structural check: empty files
        try:
            vi_text = trans_path.read_text(encoding="utf-8")
        except OSError as e:
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="error",
                    message=f"Failed to read translated file: {e}",
                )
            )
            continue

        if not vi_text.strip():
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="error",
                    message=f"Translated file is empty: '{entry.translation_filename}'.",
                )
            )
            continue

        raw_text = None
        raw_read_error = None
        if raw_path.is_file():
            try:
                raw_text = raw_path.read_text(encoding="utf-8")
            except OSError as e:
                raw_read_error = e

        # D. Completeness: unbalanced quotes and brackets
        double_quotes = vi_text.count('"')
        if double_quotes % 2 != 0:
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="warning",
                    message='Unbalanced standard double quotes (") detected.',
                    details={"count": double_quotes},
                )
            )

        curly_double = vi_text.count("“") - vi_text.count("”")
        if curly_double != 0:
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="warning",
                    message=f"Unbalanced curly double quotes (“ vs ”: difference is {curly_double}).",
                    details={"difference": curly_double},
                )
            )

        vi_sq_clean = _INTRAWORD_CURLY_APOSTROPHE_RE.sub("", vi_text)
        curly_single = vi_sq_clean.count("‘") - vi_sq_clean.count("’")
        if curly_single != 0:
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="warning",
                    message=f"Unbalanced curly single quotes (‘ vs ’: difference is {curly_single}).",
                    details={"difference": curly_single},
                )
            )

        cjk_quotes_1 = vi_text.count("「") - vi_text.count("」")
        if cjk_quotes_1 != 0:
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="warning",
                    message=f"Unbalanced CJK quote brackets (「 vs 」: difference is {cjk_quotes_1}).",
                    details={"difference": cjk_quotes_1},
                )
            )

        cjk_quotes_2 = vi_text.count("『") - vi_text.count("』")
        if cjk_quotes_2 != 0:
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="warning",
                    message=f"Unbalanced CJK nested quote brackets (『 vs 』: difference is {cjk_quotes_2}).",
                    details={"difference": cjk_quotes_2},
                )
            )

        parentheses = vi_text.count("(") - vi_text.count(")")
        if parentheses != 0:
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="warning",
                    message=f"Unbalanced parentheses (( vs )): difference is {parentheses}).",
                    details={"difference": parentheses},
                )
            )

        # E. Completeness: missing terminal punctuation (source-aware)
        content = _strip_terminal_wrappers(vi_text)
        raw_ends_with_punct = True
        is_short_ratio = False
        if raw_text is not None:
            raw_content = _strip_terminal_wrappers(raw_text)
            raw_ends_with_punct = bool(
                raw_content and raw_content[-1] in _RAW_TERMINAL_PUNCT
            )
            raw_stripped_len = len(raw_text.strip())
            if raw_stripped_len > 0:
                cjk_n = len(re.findall(r"[\u4e00-\u9fff]", raw_text))
                if cjk_n >= 100 and (len(vi_text.strip()) / raw_stripped_len) < 1.8:
                    is_short_ratio = True

        if (
            content
            and content[-1] not in _VI_TERMINAL_PUNCT
            and not content.endswith("...")
            and (raw_ends_with_punct or is_short_ratio)
        ):
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.STRUCTURAL,
                    severity="warning",
                    message=f"Chapter translation is missing terminal punctuation (ends with '{content[-1]}').",
                    details={
                        "ending_char": content[-1],
                        "code": "missing_terminal_punctuation",
                        "target_line": len(vi_text.rstrip().splitlines()),
                    },
                )
            )

        # F. Chinese Residue Check
        lines = vi_text.splitlines()
        chapter_residue_count = 0
        max_residue_findings = 50

        for line_idx, line in enumerate(lines, 1):
            if chapter_residue_count >= max_residue_findings:
                findings.append(
                    QAFinding(
                        chapter_id=cid,
                        finding_type=QAFindingType.RESIDUE,
                        severity="warning",
                        message=f"Too many Chinese residue findings. Capping details at {max_residue_findings}.",
                    )
                )
                break

            for match in CJK_REGEX.finditer(line):
                chapter_residue_count += 1
                if chapter_residue_count > max_residue_findings:
                    break

                char = match.group()
                col = match.start() + 1
                snippet_start = max(0, match.start() - 20)
                snippet_end = min(len(line), match.end() + 20)
                snippet = line[snippet_start:snippet_end]

                findings.append(
                    QAFinding(
                        chapter_id=cid,
                        finding_type=QAFindingType.RESIDUE,
                        severity="warning",
                        message=f"Chinese residue '{char}' detected at line {line_idx}, col {col}.",
                        details={
                            "line": line_idx,
                            "column": col,
                            "char": char,
                            "snippet": f"...{snippet}...",
                        },
                    )
                )

        # G. Rejected glossary alias checks
        if raw_text is not None:
            if glossary_load_error is not None:
                findings.append(
                    QAFinding(
                        chapter_id=cid,
                        finding_type=QAFindingType.GLOSSARY,
                        severity="warning",
                        message=f"Failed to build glossary context for alias check: {glossary_load_error}",
                    )
                )
            elif preloaded_aliases:
                try:
                    context = build_chapter_glossary_context(
                        workspace_root,
                        cid,
                        raw_text,
                        glossary=alias_glossary,
                        rejected_aliases=preloaded_aliases,
                    )
                    for usage in find_rejected_alias_usages(context, vi_text):
                        findings.append(
                            QAFinding(
                                chapter_id=cid,
                                finding_type=QAFindingType.GLOSSARY,
                                severity="error",
                                message=(
                                    f"Rejected glossary alias '{usage['rejected_alias']}' "
                                    f"used for '{usage['term']}'. Expected "
                                    f"'{usage['expected_translation']}'."
                                ),
                                details=usage,
                            )
                        )
                except Exception as e:
                    findings.append(
                        QAFinding(
                            chapter_id=cid,
                            finding_type=QAFindingType.GLOSSARY,
                            severity="warning",
                            message=f"Failed to build glossary context for alias check: {e}",
                        )
                    )

        # G2. Style guardrail: modern pronouns inside archaic/xianxia prose
        if style is not None and style.tone == "archaic":
            pronoun_hits = _find_archaic_modern_pronoun_hits(vi_text)
            if pronoun_hits:
                first_line, first_token, first_snippet = pronoun_hits[0]
                findings.append(
                    QAFinding(
                        chapter_id=cid,
                        finding_type=QAFindingType.STYLE,
                        severity="warning",
                        message=(
                            f"Modern pronoun usage in archaic style ({len(pronoun_hits)} match(es), "
                            f"first '{first_token}' at line {first_line})."
                        ),
                        details={
                            "count": len(pronoun_hits),
                            "first_line": first_line,
                            "code": "modern_pronoun",
                            "target_line": first_line,
                            "first_token": first_token,
                            "snippet": first_snippet,
                        },
                    )
                )

        # H. Abnormal character length checks
        if raw_text is not None:
            try:
                raw_chars = len(raw_text.strip())
                vi_chars = len(vi_text.strip())

                if raw_chars > 0:
                    ratio = vi_chars / raw_chars
                    cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", raw_text))
                    if cjk_chars >= 100:
                        is_abnormal = ratio < 1.8 or ratio > 5.5
                    elif cjk_chars == 0:
                        is_abnormal = ratio < 0.6 or ratio > 5.5
                    else:
                        is_abnormal = False
                    if is_abnormal:
                        findings.append(
                            QAFinding(
                                chapter_id=cid,
                                finding_type=QAFindingType.LENGTH,
                                severity="warning",
                                message=f"Abnormal character length ratio of {ratio:.2f} (Vietnamese: {vi_chars} chars, Chinese: {raw_chars} chars).",
                                details={
                                    "ratio": ratio,
                                    **(
                                        {"code": "low_length_ratio"}
                                        if ratio < 1.8
                                        else {}
                                    ),
                                    "vietnamese_chars": vi_chars,
                                    "chinese_chars": raw_chars,
                                },
                            )
                        )
            except OSError as e:
                raw_read_error = e
        if raw_read_error is not None:
            findings.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.LENGTH,
                    severity="warning",
                    message=(
                        "Failed to read raw Chinese chapter file to perform "
                        f"length check: {raw_read_error}"
                    ),
                )
            )

    # 4. Unresolved Glossary Conflicts
    if paths.glossary_conflicts.is_file():
        try:
            conflict_report = load_yaml_model(
                paths.glossary_conflicts, GlossaryConflictReport
            )
            for conflict in conflict_report.conflicts:
                findings.append(
                    QAFinding(
                        chapter_id=conflict.chapter_id,
                        finding_type=QAFindingType.GLOSSARY,
                        severity="error",
                        message=f"Unresolved glossary conflict for '{conflict.term}': existing '{conflict.existing_translation}' vs proposed '{conflict.proposed_translation}'.",
                        details={
                            "term": conflict.term,
                            "existing_translation": conflict.existing_translation,
                            "existing_source": conflict.existing_source,
                            "proposed_translation": conflict.proposed_translation,
                            "proposed_source": conflict.proposed_source,
                        },
                    )
                )
        except Exception as e:
            findings.append(
                QAFinding(
                    chapter_id=1,
                    finding_type=QAFindingType.GLOSSARY,
                    severity="warning",
                    message=f"Failed to parse glossary conflict report: {e}",
                )
            )

    # 4b. Optional Hybrid Glossary Adherence Warnings
    matched = _merge_quality(
        workspace_root,
        {
            entry.chapter_id: paths.translations / entry.translation_filename
            for entry in catalog.chapters
        },
        findings,
    )
    try:
        legacy = load_legacy(workspace_root)
    except (ValueError, OSError, RuntimeError):
        findings.append(
            _quality_error(
                1,
                "invalid_adherence_sidecar",
                "Invalid or unreadable glossary-adherence-warnings.yaml.",
            )
        )
        legacy = {}
    for cid, missing_terms in sorted(legacy.items()):
        if cid in matched:
            continue
        summary_terms = ", ".join(
            f"{m.get('term')}->{m.get('expected')}" for m in missing_terms[:5]
        )
        findings.append(
            QAFinding(
                chapter_id=cid,
                finding_type=QAFindingType.GLOSSARY,
                severity="warning",
                message=(
                    f"Glossary adherence warning: {len(missing_terms)} term(s) "
                    f"missing after local repair ({summary_terms})."
                ),
                details={"missing_terms": missing_terms},
            )
        )

    # 5. Compile summary statistics
    error_count = sum(1 for f in findings if f.severity == "error")
    warning_count = sum(1 for f in findings if f.severity == "warning")

    summary = {
        "total_chapters": total_chapters,
        "findings_count": len(findings),
        "error_count": error_count,
        "warning_count": warning_count,
        "passed": error_count == 0,
    }

    return QAReport(
        schema_version=1,
        generated_at=datetime.now(),
        summary=summary,
        findings=findings,
    )


def merge_ledger_findings(
    report: QAReport,
    ledger_findings: list[dict],
    current_hashes: dict[int, str],
) -> QAReport:
    """Merge hash-matched v2.12 ledger findings into QAReport, preserving internal metadata."""
    merged = list(report.findings)
    seen: set[tuple[int, str, str]] = set()
    for item in ledger_findings:
        if bool(item.get("resolved")):
            continue
        internal_sev = str(item.get("severity") or "warning").lower()
        if internal_sev == "info":
            continue
        cid = int(item["chapter_id"])
        reason_code = str(item.get("reason_code") or "semantic_qa")
        expected_hash = current_hashes.get(cid)
        item_hash = str(item.get("content_hash") or "")
        if expected_hash and item_hash and item_hash != expected_hash:
            merged.append(
                QAFinding(
                    chapter_id=cid,
                    finding_type=QAFindingType.SEMANTIC,
                    severity="error",
                    message=f"Stale QA ledger finding hash mismatch for chapter {cid} ({reason_code}).",
                    details={
                        "reason_code": "stale_hash",
                        "original_reason_code": reason_code,
                        "internal_severity": "error",
                        "expected_hash": expected_hash,
                        "finding_hash": item_hash,
                    },
                )
            )
            continue
        dedup = (cid, reason_code, item_hash)
        if dedup in seen:
            continue
        seen.add(dedup)
        public_sev = "error" if internal_sev in ("error", "critical") else "warning"
        merged.append(
            QAFinding(
                chapter_id=cid,
                finding_type=QAFindingType.SEMANTIC,
                severity=public_sev,
                message=f"Verified QA finding ({reason_code}) on chapter {cid}.",
                details={
                    **(item.get("payload") or {}),
                    "reason_code": reason_code,
                    "internal_severity": internal_sev,
                    "content_hash": item_hash,
                },
            )
        )
    error_count = sum(1 for f in merged if f.severity == "error")
    warning_count = sum(1 for f in merged if f.severity == "warning")
    summary = {
        **report.summary,
        "findings_count": len(merged),
        "error_count": error_count,
        "warning_count": warning_count,
        "passed": error_count == 0,
    }
    return QAReport(
        schema_version=report.schema_version,
        generated_at=report.generated_at,
        summary=summary,
        findings=merged,
    )
