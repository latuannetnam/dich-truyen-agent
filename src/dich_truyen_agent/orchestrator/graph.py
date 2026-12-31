from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from collections.abc import Callable
from typing import Any

import yaml
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from dich_truyen_agent.checkpoints import (
    approve_current_qa,
    approve_full_crawl,
    check_orchestrator_gate,
)
from dich_truyen_agent.crawl_probe import probe_crawl_profile
from dich_truyen_agent.crawl_profiles import install_local_profile
from dich_truyen_agent.crawl_reports import build_crawl_report
from dich_truyen_agent.export import export_book
from dich_truyen_agent.glossary import (
    GlossaryBaselineSnapshot,
    reconcile_staged_proposals_yaml,
    validate_staged_glossary_consistency,
    write_delta_glossary_context,
    write_session_glossary_context,
)
from dich_truyen_agent.models import (
    ApprovalScope,
    BookMetadata,
    BookState,
    ChapterCatalog,
    CheckpointType,
    CrawlReport,
    CrawlSettings,
    GlossaryTerm,
    OperationResult,
    OperationStatus,
    QAReport,
    StageStatus,
    TranslationSettings,
)
from dich_truyen_agent.qa import run_qa_check
from dich_truyen_agent.orchestrator.attempts import AttemptJournal
from dich_truyen_agent.orchestrator.models import (
    OrchestratorConfig,
    RunOutcome,
    RunPolicy,
    RunSummary,
)
from dich_truyen_agent.orchestrator.quota import (
    QuotaSnapshot,
    UltraQuotaGuard,
    is_quota_exhaustion_error,
    is_recitation_or_copyright_block,
    is_third_party_model,
)
from dich_truyen_agent.orchestrator.runners import resolve_model_for_phase
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from dich_truyen_agent.orchestrator.runners.base import HarnessRunner
from dich_truyen_agent.orchestrator.session_budget import (
    AdaptiveSessionController,
    count_cjk_chars,
    should_probe_quota_mid_session,
)
from dich_truyen_agent.orchestrator.state import BookOrchestratorState
from dich_truyen_agent.orchestrator.tracer import (
    ActivityTracer,
    format_bounded_failure_reason,
)
from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps
from dich_truyen_agent.paths import find_project_root, workspace_paths
from dich_truyen_agent.storage import (
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
    sha256_file,
)
from dich_truyen_agent.text_norm import (
    normalize_cjk_punctuation,
    normalize_staged_chapter_header,
)
from dich_truyen_agent.workspace import (
    _write_prev_tail_excerpt,
    get_staging_paths,
    next_translation_work_item,
    promote_chapter_translation,
    recover_chapter_promotion,
    verify_staged_chapter,
)

_CRAWL_PROFILE_SCHEMA_TEMPLATE = """\
```yaml
schema_version: 1
domain: "<source-host-without-port>"
index:
  chapter_link_selector: "<CSS selector for chapter <a> links>"
  pagination_selector: null
  list_section_selectors: []
chapter:
  title_selector: "<CSS selector for chapter title>"
  content_selector: "<CSS selector for chapter body>"
  remove_selectors:
    - "script"
    - "style"
    - ".ad"
encoding:
  index: null  # e.g. "utf-8" or "gbk", or null for auto
  chapter: null
validation:
  min_chapter_characters: 100
browser:
  enabled: false
  navigation:
    wait_until: "domcontentloaded"
    timeout_milliseconds: 30000
  actions: []
```"""

_LEAN_TRANSLATION_OVERRIDE = """\
## 2-Turn Lean Execution Contract (Mandatory)
- Turn 1: Call `view_file` in parallel on `style_path` (first turn of session only), `raw_path`, `glossary_context_path` (if not `null`), and `prev_tail_path` (if not `null`). Skip `view_file` on any field whose value is `null` (reusing session glossary and prior translated chapter already in session history). NEVER read raw `glossary.yaml` or full previous chapter files directly.
- Turn 2: Apply the register and universal craft guidelines above, format line 1 as `# Chương <chapter_id>: <Tiêu đề Hán-Việt>` with full Vietnamese diacritics, perform an internal mental self-check (do NOT call `view_file` on `staged_txt` again), write `staged_txt` (and `staged_yaml` only when proposing new terms) using `write_to_file`, and immediately return the final JSON block."""


_FENCED_JSON_BLOCK_RE = re.compile(
    r"```(?:json)?\s*\r?\n?(.*?)\r?\n?```",
    re.DOTALL | re.IGNORECASE,
)


def _unlink_if_exists(path: Path) -> None:
    if path.is_file():
        try:
            path.unlink()
        except OSError:
            pass


def _snapshot_dir_stats(
    directory: Path, pattern_suffix: str = ".txt"
) -> dict[str, tuple[int, int]]:
    """Snapshot (st_mtime_ns, st_size) for matching files via os.scandir without opening files."""
    if not directory.is_dir():
        return {}
    stats: dict[str, tuple[int, int]] = {}
    with os.scandir(directory) as entries:
        for entry in entries:
            if pattern_suffix and not entry.name.endswith(pattern_suffix):
                continue
            try:
                if not entry.is_file():
                    continue
                st = entry.stat()
            except OSError:
                continue
            stats[entry.name] = (st.st_mtime_ns, st.st_size)
    return stats


def _build_translation_sha_map(
    catalog: ChapterCatalog, bstate: BookState
) -> dict[str, str]:
    """Map completed translation filenames to their recorded SHA-256 digests in state.yaml."""
    filename_by_id = {ch.chapter_id: ch.translation_filename for ch in catalog.chapters}
    shas: dict[str, str] = {}
    for ch_state in bstate.chapters:
        if (
            ch_state.translation.status is StageStatus.COMPLETED
            and ch_state.translation.sha256
        ):
            fname = filename_by_id.get(ch_state.chapter_id)
            if fname:
                shas[fname] = ch_state.translation.sha256
    return shas


def _find_mutated_translation(
    translations_dir: Path,
    pre_stats: dict[str, tuple[int, int]],
    post_stats: dict[str, tuple[int, int]],
    expected_shas: dict[str, str],
) -> str | None:
    """Detect added, deleted, or modified translation files with targeted SHA-256 checks."""
    if post_stats == pre_stats:
        return None
    for name in sorted(set(pre_stats) | set(post_stats)):
        if name not in post_stats or name not in pre_stats:
            return f"translations/{name}"
        if post_stats[name] != pre_stats[name]:
            expected = expected_shas.get(name)
            if expected is None:
                return f"translations/{name}"
            file_path = translations_dir / name
            curr = sha256_file(file_path) if file_path.is_file() else None
            if curr != expected:
                return f"translations/{name}"
    return None


def _extract_surgical_patch_json(response_text: str) -> dict[str, Any] | None:
    """Extract a JSON object from raw or markdown-fenced LLM output."""
    for match in _FENCED_JSON_BLOCK_RE.finditer(response_text):
        candidate = match.group(1).strip()
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    stripped = response_text.strip()
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(stripped[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


def _parse_and_apply_surgical_line_patch(
    staged_txt: Path,
    response_text: str,
    *,
    expected_chapter_id: int,
    allowed_lines: set[int],
) -> OperationResult:
    """Validate and apply an in-session JSON line patch to staged_txt atomically."""
    if not response_text or not response_text.strip():
        return OperationResult(
            status=OperationStatus.ERROR,
            reason="empty surgical patch response",
        )
    if not staged_txt.is_file():
        return OperationResult(
            status=OperationStatus.ERROR,
            reason=f"staged translation file missing before surgical patch: {staged_txt}",
        )

    payload = _extract_surgical_patch_json(response_text)
    if payload is None:
        return OperationResult(
            status=OperationStatus.ERROR,
            reason="invalid JSON in surgical patch response",
        )

    if payload.get("status") != "patched":
        return OperationResult(
            status=OperationStatus.ERROR,
            reason=f"unexpected surgical patch status: {payload.get('status')!r}",
        )

    raw_cid = payload.get("chapter_id")
    if raw_cid is not None:
        if (
            isinstance(raw_cid, bool)
            or not isinstance(raw_cid, int)
            or raw_cid != expected_chapter_id
        ):
            return OperationResult(
                status=OperationStatus.ERROR,
                reason=(
                    f"surgical patch chapter_id mismatch: expected {expected_chapter_id}, "
                    f"got {raw_cid!r}"
                ),
            )

    patches = payload.get("line_patches")
    if not isinstance(patches, list) or not patches:
        return OperationResult(
            status=OperationStatus.ERROR,
            reason="surgical patch missing non-empty line_patches list",
        )

    original_text = staged_txt.read_text(encoding="utf-8")
    trailing_newline = original_text.endswith(("\n", "\r"))
    lines = original_text.splitlines()

    updates: dict[int, str] = {}
    for entry in patches:
        if not isinstance(entry, dict):
            return OperationResult(
                status=OperationStatus.ERROR,
                reason="surgical patch entry must be a JSON object",
            )
        line_no = entry.get("line")
        if isinstance(line_no, bool) or not isinstance(line_no, int):
            return OperationResult(
                status=OperationStatus.ERROR,
                reason=f"surgical patch line must be an integer, got {line_no!r}",
            )
        if line_no not in allowed_lines:
            return OperationResult(
                status=OperationStatus.ERROR,
                reason=f"surgical patch targeted unrequested line {line_no}",
            )
        if line_no < 1 or line_no > len(lines):
            return OperationResult(
                status=OperationStatus.ERROR,
                reason=f"surgical patch line {line_no} out of range 1..{len(lines)}",
            )
        if line_no in updates:
            return OperationResult(
                status=OperationStatus.ERROR,
                reason=f"duplicate surgical patch for line {line_no}",
            )
        new_text = entry.get("text")
        if not isinstance(new_text, str):
            return OperationResult(
                status=OperationStatus.ERROR,
                reason=f"surgical patch text for line {line_no} must be a string",
            )
        if "\n" in new_text or "\r" in new_text:
            return OperationResult(
                status=OperationStatus.ERROR,
                reason=f"surgical patch text for line {line_no} must not contain newlines",
            )
        if not new_text.strip():
            return OperationResult(
                status=OperationStatus.ERROR,
                reason=f"surgical patch text for line {line_no} must be non-empty",
            )
        updates[line_no] = new_text

    patched_lines = list(lines)
    for line_no, new_text in updates.items():
        patched_lines[line_no - 1] = new_text

    rebuilt = "\n".join(patched_lines)
    if trailing_newline:
        rebuilt += "\n"
    rebuilt = normalize_staged_chapter_header(rebuilt, expected_chapter_id)
    rebuilt = normalize_cjk_punctuation(rebuilt)
    atomic_write_text(staged_txt, rebuilt)

    return OperationResult(
        status=OperationStatus.OK,
        reason=f"applied {len(updates)} surgical line patch(es)",
        data={"patched_lines": sorted(updates.keys())},
    )


def _load_staged_proposals_for_check(
    staged_yaml: Path, chapter_id: int
) -> tuple[dict[str, GlossaryTerm] | None, str | None]:
    """Load staged proposals YAML matching promote_chapter_translation semantics."""
    proposals: dict[str, GlossaryTerm] = {}
    if not staged_yaml.is_file():
        return proposals, None
    try:
        with staged_yaml.open(encoding="utf-8") as stream:
            proposals_raw = yaml.safe_load(stream)
        if proposals_raw and isinstance(proposals_raw, dict):
            for term, data in proposals_raw.items():
                if not isinstance(data, dict):
                    data = {}
                proposals[term] = GlossaryTerm(
                    translation=data.get("translation", ""),
                    category=data.get("category", "other"),
                    source=f"chapter_{chapter_id}_proposal",
                    is_canonical=False,
                    note=data.get("note"),
                    narrator_pronoun=(
                        data.get("narrator_pronoun") or data.get("pronoun")
                    ),
                    dialogue_pronouns=(
                        data.get("dialogue_pronouns") or data.get("address")
                    ),
                )
        return proposals, None
    except Exception as err:
        return None, f"invalid staged proposals YAML syntax: {err}"


def _add_line_issue(
    issues_by_line: dict[int, tuple[str, list[str]]],
    line_no: int,
    line_text: str,
    note: str,
) -> None:
    if line_no not in issues_by_line:
        issues_by_line[line_no] = (line_text, [note])
        return
    existing_text, notes = issues_by_line[line_no]
    if note not in notes:
        notes.append(note)
    issues_by_line[line_no] = (existing_text, notes)


def _record_glossary_entry_issues(
    issues_by_line: dict[int, tuple[str, list[str]]],
    entry: dict[str, Any],
    staged_lines: list[str],
    note: str,
) -> None:
    matches = entry.get("matches")
    if isinstance(matches, list) and matches:
        for m in matches:
            line_no = m.get("line")
            if isinstance(line_no, int) and line_no >= 1:
                line_text = str(
                    m.get("text")
                    if m.get("text") is not None
                    else (
                        staged_lines[line_no - 1]
                        if line_no <= len(staged_lines)
                        else ""
                    )
                )
                _add_line_issue(issues_by_line, line_no, line_text, note)
        return
    for line_no in entry.get("lines") or []:
        if isinstance(line_no, int) and 1 <= line_no <= len(staged_lines):
            _add_line_issue(issues_by_line, line_no, staged_lines[line_no - 1], note)


def _collect_surgical_line_issues(
    verify_res: OperationResult | None,
    glossary_res: OperationResult | None,
    staged_lines: list[str],
) -> dict[int, tuple[str, list[str]]]:
    """Aggregate 1-based line diagnostics from CJK and glossary checks."""
    issues_by_line: dict[int, tuple[str, list[str]]] = {}

    if verify_res is not None and verify_res.status is not OperationStatus.OK:
        v_data = verify_res.data if isinstance(verify_res.data, dict) else {}
        for item in v_data.get("bad_lines") or []:
            line_no = item.get("line")
            if not isinstance(line_no, int) or line_no < 1:
                continue
            chars = ", ".join(str(c) for c in (item.get("chars") or []))
            line_text = str(
                item.get("text")
                if item.get("text") is not None
                else (staged_lines[line_no - 1] if line_no <= len(staged_lines) else "")
            )
            _add_line_issue(
                issues_by_line,
                line_no,
                line_text,
                f"còn chữ Hán: {chars} -> Dịch nốt chữ Hán sang tiếng Việt hợp ngữ cảnh",
            )

    if glossary_res is not None and glossary_res.status is not OperationStatus.OK:
        g_data = glossary_res.data if isinstance(glossary_res.data, dict) else {}
        for conflict in g_data.get("proposal_conflicts") or []:
            note = (
                f'dùng sai "{conflict.get("proposed_translation", "")}", '
                f'bắt buộc dùng "{conflict.get("existing_translation", "")}" '
                f"cho {conflict.get('term', '')} -> "
                f'Đổi sang "{conflict.get("existing_translation", "")}" '
                f"và chỉnh loại từ xung quanh cho tự nhiên"
            )
            _record_glossary_entry_issues(issues_by_line, conflict, staged_lines, note)

        for alias in g_data.get("rejected_alias_usages") or []:
            note = (
                f'dùng sai "{alias.get("rejected_alias", "")}", '
                f'bắt buộc dùng "{alias.get("expected_translation", "")}" '
                f"cho {alias.get('term', '')} -> "
                f'Đổi sang "{alias.get("expected_translation", "")}" '
                f"và chỉnh loại từ xung quanh cho tự nhiên"
            )
            _record_glossary_entry_issues(issues_by_line, alias, staged_lines, note)

    return issues_by_line


def _build_surgical_repair_prompt(
    chapter_id: int, issues_by_line: dict[int, tuple[str, list[str]]]
) -> str:
    """Build the JSON-only surgical line-patch prompt for an active warm session."""
    lines = [
        "[SURGICAL REPAIR — JSON PATCH ONLY]",
        "Không gọi bất kỳ tool nào (`view_file`, `write_to_file`, v.v.).",
        "Giữ nguyên toàn bộ các dòng khác của bản nháp; chỉ sửa đúng các dòng được liệt kê dưới đây.",
        "Chỉ xuất DUY NHẤT 1 khối JSON theo đúng schema sau (mỗi `text` nằm trên một dòng, không chứa ký tự xuống dòng):",
        "```json",
        "{",
        '  "status": "patched",',
        f'  "chapter_id": {chapter_id},',
        '  "line_patches": [',
        '    {"line": <số dòng 1-based>, "text": "<toàn bộ dòng đã sửa trên một dòng>"}',
        "  ]",
        "}",
        "```",
        "",
        "Các dòng cần sửa:",
    ]
    for line_no in sorted(issues_by_line.keys()):
        line_text, reasons = issues_by_line[line_no]
        lines.append(f'Dòng {line_no} ({"; ".join(reasons)}): "{line_text}"')
    return "\n".join(lines) + "\n"


def _plan_session_window_raw_paths(
    paths: Any,
    catalog: ChapterCatalog,
    bstate: BookState,
    *,
    start_chapter_id: int,
    start_raw_path: Path,
    start_raw_cjk: int,
    active_model: str | None,
    config: OrchestratorConfig | None,
    controller: AdaptiveSessionController,
    supports_stream: bool,
    explicit_batch_size: int | None,
) -> list[Path]:
    """Collect consecutive same-model pending raw paths fitting the Turn-1 session window."""
    if not supports_stream:
        return [start_raw_path]

    state_by_id = {ch.chapter_id: ch for ch in bstate.chapters}
    upcoming_cjk: list[tuple[int, int]] = [(start_chapter_id, start_raw_cjk)]
    raw_path_by_id: dict[int, Path] = {start_chapter_id: start_raw_path}

    for ch in catalog.chapters:
        if ch.chapter_id <= start_chapter_id:
            continue
        ch_state = state_by_id.get(ch.chapter_id)
        if ch_state and ch_state.translation.status is StageStatus.COMPLETED:
            continue
        cand_model = (
            resolve_model_for_phase(
                "chapter_translation",
                global_model=config.global_model,
                translation_model=config.translation_model,
                escalation_model=config.escalation_model,
                chapter_id=ch.chapter_id,
                attempt=1,
                seed_chapters=config.seed_chapters,
            )
            if config
            else None
        )
        if cand_model != active_model:
            break
        cand_raw = paths.raw / ch.raw_filename
        if not cand_raw.is_file():
            break
        try:
            cand_cjk = count_cjk_chars(cand_raw.read_text(encoding="utf-8"))
        except OSError:
            break
        upcoming_cjk.append((ch.chapter_id, cand_cjk))
        raw_path_by_id[ch.chapter_id] = cand_raw

    planned_ids = controller.plan_session_window(
        upcoming_cjk,
        explicit_batch_size=explicit_batch_size,
    )
    if not planned_ids:
        return [start_raw_path]
    return [raw_path_by_id[cid] for cid in planned_ids if cid in raw_path_by_id]


def _load_agent_persona(project_root: Path, filename: str) -> str:
    """Load canonical persona markdown from `.harness/source/agents/` if available."""
    candidates = [
        project_root / ".harness" / "source" / "agents" / filename,
        Path(__file__).resolve().parents[3]
        / ".harness"
        / "source"
        / "agents"
        / filename,
    ]
    for path in candidates:
        if path.is_file():
            try:
                return path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
    return ""


def _build_metadata_prompt(
    project_root: Path,
    metadata: BookMetadata,
    book_yaml_path: Path,
    author_unresolved: bool,
    intro_file: Path,
) -> str:
    persona = _load_agent_persona(project_root, "metadata-translator.md")
    has_intro = author_unresolved and intro_file.is_file()
    if persona and not has_intro:
        persona = persona.replace(" (`catalog_intro.txt`)", "").replace(
            "catalog_intro.txt", "catalog intro file"
        )

    intro_context_line = (
        f"Catalog intro context path: {intro_file}\n" if has_intro else ""
    )
    author_instructions = ""
    if author_unresolved:
        if has_intro:
            author_instructions = (
                "Source author is 'Unknown'. Please inspect 'Catalog intro context path' using Read tool,\n"
                "identify the Chinese author from context without assuming fixed formatting, and update\n"
                "'author' in book.yaml with the discovered Chinese name.\n"
            )
        else:
            author_instructions = (
                "Source author is 'Unknown' and catalog intro file is absent. Keep author as 'Unknown'\n"
                "and set translated_author to 'Khuyết Danh'.\n"
            )

    prefix = f"{persona}\n\n## Task Inputs\n" if persona else ""
    return (
        f"{prefix}"
        f"Translate novel metadata in book.yaml for book: {metadata.title}\n"
        f"Path to book.yaml: {book_yaml_path}\n"
        f"Source title: {metadata.title}\n"
        f"Source author: {metadata.author or 'Unknown'}\n"
        f"{intro_context_line}"
        f"{author_instructions}"
        "Please update book.yaml with resolved author, translated_title, and translated_author in Vietnamese.\n"
        "Do NOT modify chapters.yaml or state.yaml.\n"
    )


def _build_profile_repair_prompt(
    metadata: BookMetadata, error_message: str, candidate_path: Path
) -> str:
    return (
        "You are a crawl profile diagnostics specialist. Inspect the target URL and "
        "produce a valid YAML CrawlProfile matching this exact schema:\n"
        f"{_CRAWL_PROFILE_SCHEMA_TEMPLATE}\n\n"
        f"Repair crawl profile for book: {metadata.title}\n"
        f"Source URL: {metadata.source_url}\n"
        f"Error details: {error_message}\n"
        f"Write your proposed crawl profile ONLY to candidate path: {candidate_path}\n"
        "Do NOT modify book.yaml, chapters.yaml, or state.yaml.\n"
    )


def _build_translation_prompt(
    project_root: Path,
    chapter_id: int,
    work_data: dict[str, Any],
    staged_txt: Path,
    staged_yaml: Path,
    *,
    include_persona: bool,
    last_err: str | None = None,
) -> str:
    prev_tail = work_data.get("prev_tail_path")
    glossary_ctx = work_data.get("glossary_context_path")
    lines: list[str] = []

    if include_persona:
        persona = _load_agent_persona(project_root, "translator.md")
        if persona:
            lines.append(persona)
            if "prev_tail_path" not in persona:
                lines.append("")
                lines.append(_LEAN_TRANSLATION_OVERRIDE)
        else:
            lines.append(_LEAN_TRANSLATION_OVERRIDE)
        lines.append("")
        lines.append("## Chapter Task")
    else:
        lines.append(
            "Continue in 2-turn lean mode using the persona, craft rules, and style guidelines already loaded in this session.\n"
            "Turn 1: parallel `view_file` on `raw_path`, `glossary_context_path` (if not `null`; delta terms to apply alongside the session glossary), and `prev_tail_path` (if not `null`). "
            "Skip `view_file` on any field whose value is `null` (reusing session glossary and prior translated chapter already in session history).\n"
            "Turn 2: internal mental self-check, `write_to_file` `staged_txt` (and `staged_yaml` only if new terms exist), return JSON immediately."
        )

    lines.append(
        f"Translate chapter {chapter_id}: {work_data.get('original_title', '')}"
    )
    lines.append(f"chapter_id: {chapter_id}")
    lines.append(f"raw_path: {work_data.get('raw_path')}")
    if include_persona:
        lines.append(f"style_path: {work_data.get('style_path')}")
    lines.append(f"glossary_context_path: {glossary_ctx if glossary_ctx else 'null'}")
    lines.append(f"prev_tail_path: {prev_tail if prev_tail else 'null'}")
    lines.append(f"staged_txt: {staged_txt}")
    lines.append(f"staged_yaml: {staged_yaml}")
    lines.append("Translate the chapter from raw_path into staged_txt.")
    lines.append("Optional glossary additions may be proposed in staged_yaml.")
    lines.append(
        "Do NOT read glossary.yaml directly and do NOT modify book.yaml, chapters.yaml, state.yaml, or any existing files in translations/."
    )
    if last_err:
        lines.append("")
        lines.append(f"[PREVIOUS ATTEMPT FAILED — FIX THIS ISSUE]: {last_err}")

    return "\n".join(lines) + "\n"


def _compute_crawl_evidence_hashes(
    workspace_root: Path,
    *,
    require_scope: bool = True,
) -> dict[str, str]:
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    hashes: dict[str, str] = {}
    if paths.chapters.is_file():
        hashes["chapters.yaml"] = sha256_file(paths.chapters)
        catalog = load_yaml_model(paths.chapters, ChapterCatalog)
        for ch in catalog.chapters:
            raw_file = paths.raw / ch.raw_filename
            if raw_file.is_file():
                hashes[f"raw/{ch.raw_filename}"] = sha256_file(raw_file)
    crawl_rep = paths.reports / "crawl.yaml"
    if crawl_rep.is_file():
        hashes["reports/crawl.yaml"] = sha256_file(crawl_rep)
    if paths.book.is_file():
        meta = load_yaml_model(paths.book, BookMetadata)
        if meta.scope_managed:
            if paths.source_scope.is_file():
                hashes["reports/source-scope.yaml"] = sha256_file(paths.source_scope)
            elif require_scope:
                raise ValueError(
                    "scope_managed workspace missing reports/source-scope.yaml"
                )
    return hashes


def _compute_qa_evidence_hashes(
    workspace_root: Path,
    *,
    require_scope: bool = True,
) -> dict[str, str]:
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    hashes: dict[str, str] = {}
    if paths.chapters.is_file():
        hashes["chapters.yaml"] = sha256_file(paths.chapters)
        catalog = load_yaml_model(paths.chapters, ChapterCatalog)
        for ch in catalog.chapters:
            trans_file = paths.translations / ch.translation_filename
            if trans_file.is_file():
                hashes[f"translations/{ch.translation_filename}"] = sha256_file(
                    trans_file
                )
    if paths.state.is_file():
        hashes["state.yaml"] = sha256_file(paths.state)
    qa_rep = paths.reports / "qa-report.yaml"
    if qa_rep.is_file():
        hashes["reports/qa-report.yaml"] = sha256_file(qa_rep)
    if paths.book.is_file():
        meta = load_yaml_model(paths.book, BookMetadata)
        if meta.scope_managed:
            if paths.source_scope.is_file():
                hashes["reports/source-scope.yaml"] = sha256_file(paths.source_scope)
            elif require_scope:
                raise ValueError(
                    "scope_managed workspace missing reports/source-scope.yaml"
                )
    from dich_truyen_agent.checkpoints import qa_revision_evidence

    hashes.update(qa_revision_evidence(workspace_root))
    return hashes


def _combine_error_text(res: Any, res_data: dict[str, Any] | None = None) -> str:
    """Join non-empty runner failure_detail and JSON error strings for quota/error detection."""
    data = (
        res_data
        if isinstance(res_data, dict)
        else (res.data if isinstance(getattr(res, "data", None), dict) else {})
    )
    parts = [
        str(part).strip()
        for part in (getattr(res, "failure_detail", None), data.get("error"))
        if part is not None and str(part).strip()
    ]
    return "\n".join(parts)


def make_agy_qa_batch_callable(
    *,
    runner: Any,
    workspace_root: Path,
    run_id: str,
    run_dir: Path,
    quota_guard: Any = None,
    auto_wait_5h: bool = True,
) -> Callable[..., dict[str, Any]]:
    """Build a quota-guarded, read-only agy batch QA callable shared by translate and qa nodes."""
    from dich_truyen_agent.orchestrator.quality_agent import _check_quota
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        _extract_json_object,
    )

    qa_settings = json.dumps(
        {
            "useG1Credits": False,
            "agentMode": "accept-edits",
            "toolPermission": "request-review",
            "allowNonWorkspaceAccess": False,
            "permissions": {
                "allow": [],
                "deny": [
                    "command(*)",
                    "mcp(*)",
                    "read_url(*)",
                    "execute_url(*)",
                    "write_file(*)",
                ],
            },
        },
        separators=(",", ":"),
    )

    def _agy_qa_batch(prompt: str, *, model: str, phase: str) -> dict[str, Any]:
        del phase
        q_block = _check_quota(
            quota_guard,
            model,
            auto_wait_5h=bool(auto_wait_5h),
        )
        if q_block is not None:
            return {
                "status": q_block["status"],
                "error_code": q_block.get("error_code") or q_block.get("reason"),
            }
        sess = runner.open_translation_session(
            workspace=workspace_root,
            model=model,
            run_id=run_id,
            settings_json=qa_settings,
            timeout_seconds=600,
            log_dir=run_dir / "harness",
        )
        try:
            res = sess.send_turn(prompt, timeout_seconds=600)
        finally:
            try:
                sess.close()
            except Exception:
                pass
        if res.exit_code != 0:
            return {"status": "error", "error_code": res.failure_detail}
        data = res.data if isinstance(res.data, dict) else {}
        raw_txt = str(
            data.get("response") or data.get("result") or data.get("text") or ""
        )
        parsed = _extract_json_object(raw_txt) or {}
        dur = (
            (res.ended_at - res.started_at).total_seconds()
            if res.ended_at and res.started_at
            else 0.0
        )
        return {
            "status": "ok",
            "result": parsed,
            "usage": data.get("usage") if isinstance(data.get("usage"), dict) else {},
            "duration_seconds": max(0.0, dur),
        }

    return _agy_qa_batch


def build_orchestrator_graph(
    ops: WorkspaceOps,
    runner: HarnessRunner,
    tracer: ActivityTracer | None = None,
    checkpointer: Any = None,
    journal: AttemptJournal | None = None,
    config: OrchestratorConfig | None = None,
    quota_guard: UltraQuotaGuard | None = None,
    hybrid_observer: Callable[..., None] | None = None,
    hybrid_factory: Callable[..., Any] | None = None,
) -> Any:
    """Construct and compile the LangGraph novel orchestration graph."""
    active_quota_guard = quota_guard
    if active_quota_guard is None and isinstance(runner, AgyRunner):
        active_quota_guard = UltraQuotaGuard(
            executable=runner.executable,
            floor_5h=config.quota_floor_5h if config else 0.10,
            floor_weekly=config.quota_floor_weekly if config else 0.10,
            auto_wait_5h=config.quota_auto_wait_5h if config else True,
        )
    last_quota_snapshot: QuotaSnapshot | None = None
    last_quota_probe_mono: float = 0.0

    def _quota_stop_update(
        phase: str,
        *,
        status: str,
        error_code: str | None,
        reason: str,
        reset_at: str | None,
    ) -> dict[str, Any]:
        return {
            "status": status,
            "phase": phase,
            "error_code": error_code,
            "error_message": reason,
            "quota_reset_at": reset_at,
            "quota_pause_reason": reason,
        }

    def _check_quota_gate(
        phase: str, *, model: str | None = None
    ) -> dict[str, Any] | None:
        nonlocal last_quota_snapshot, last_quota_probe_mono
        if active_quota_guard is None:
            return None
        snapshot = active_quota_guard.probe()
        last_quota_snapshot = snapshot
        last_quota_probe_mono = time.monotonic()
        if tracer is not None:
            tracer.record_quota_snapshot(snapshot.model_dump(mode="json"))
        decision = active_quota_guard.evaluate(snapshot, model=model)
        if decision.action == "proceed":
            return None
        reset_iso = decision.reset_time.isoformat() if decision.reset_time else None
        if decision.action in ("pause_weekly", "pause_5h"):
            return _quota_stop_update(
                phase,
                status="paused",
                error_code=decision.error_code,
                reason=decision.reason,
                reset_at=reset_iso,
            )
        if decision.action == "wait_5h":
            return _quota_stop_update(
                phase,
                status="quota_wait_5h",
                error_code=decision.error_code or "quota_5h_floor",
                reason=decision.reason,
                reset_at=reset_iso,
            )
        return None

    def _handle_reactive_quota_error(phase: str, detail: str) -> dict[str, Any]:
        gate = _check_quota_gate(phase)
        if gate is not None:
            return gate
        auto_wait = config.quota_auto_wait_5h if config else True
        return _quota_stop_update(
            phase,
            status="quota_wait_5h" if auto_wait else "paused",
            error_code="quota_5h_floor",
            reason=f"Quota/rate-limit error during {phase}: {detail}",
            reset_at=None,
        )

    def _record_harness_invocation(
        phase: str,
        res: Any,
        *,
        model: str | None = None,
        chapter_id: int | None = None,
        attempt: int | None = None,
        status: str = "completed",
        failure_reason: str | None = None,
        surgical_repairs: int = 0,
    ) -> None:
        if tracer is None or res is None:
            return
        res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
        inv: dict[str, Any] = {
            "phase": phase,
            "status": status,
        }
        if chapter_id is not None:
            inv["chapter_id"] = chapter_id
        if attempt is not None:
            inv["attempt"] = attempt
        if model is not None:
            inv["model"] = model
        if failure_reason is not None:
            bounded_reason = format_bounded_failure_reason(failure_reason)
            if bounded_reason:
                inv["failure_reason"] = bounded_reason
        if surgical_repairs > 0:
            inv["surgical_repairs"] = surgical_repairs
        if res_data.get("conversation_id"):
            inv["conversation_id"] = res_data["conversation_id"]
        if isinstance(res_data.get("usage"), dict) and res_data["usage"]:
            inv["usage"] = res_data["usage"]
        if "step_count" in res_data:
            inv["step_count"] = res_data["step_count"]
        if (
            isinstance(res_data.get("llm_call_count"), int)
            and not isinstance(res_data.get("llm_call_count"), bool)
            and res_data["llm_call_count"] > 0
        ):
            inv["llm_call_count"] = res_data["llm_call_count"]
        if isinstance(res_data.get("context_tokens"), int) and not isinstance(
            res_data.get("context_tokens"), bool
        ):
            inv["context_tokens"] = res_data["context_tokens"]
        if "delta_duration_seconds" in res_data:
            inv["duration_seconds"] = res_data["delta_duration_seconds"]
        elif getattr(res, "started_at", None) and getattr(res, "ended_at", None):
            inv["duration_seconds"] = round(
                max(0.0, (res.ended_at - res.started_at).total_seconds()), 3
            )
        tracer.record_invocation(inv)

    # 1. Inspect Node
    def inspect_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        decision = ops.inspect_entry(
            workspace_root,
            state["start_at"],
            state["stop_after"],
            formats=config.formats if config else None,
        )

        if decision.status == "completed":
            return {
                "status": "completed",
                "phase": decision.phase or state["stop_after"],
            }
        if decision.status == "blocked":
            return {
                "status": "blocked",
                "error_message": decision.reason,
                "error_code": decision.missing_gate,
            }

        # Status == "enter"
        target_phase = decision.phase or "crawl"
        return {"phase": target_phase, "status": "running"}

    # 2. Crawl Node
    def crawl_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)

        # Check if catalog already has discovered chapters and all raw files completed
        if paths.chapters.is_file() and paths.state.is_file():
            try:
                catalog = load_yaml_model(paths.chapters, ChapterCatalog)
                bstate = load_yaml_model(paths.state, BookState)
                if catalog.chapters:
                    completed_raw = sum(
                        1
                        for ch in bstate.chapters
                        if ch.raw.status is StageStatus.COMPLETED
                        and (
                            paths.raw / catalog.chapters[ch.chapter_id - 1].raw_filename
                        ).is_file()
                    )
                    if completed_raw == len(catalog.chapters):
                        # All raw files are ready; skip downloading and go straight to report
                        return {"phase": "crawl_report"}
            except Exception:
                pass

        # Execute crawl subprocess via ops
        timeout = config.crawl_timeout_seconds if config else 1800
        delay = 3.0
        scope_limit = getattr(config, "scope_limit", None) if config else None
        crawl_res = ops.run_crawl(
            workspace_root,
            max_chapters=0,
            scope_limit=scope_limit,
            delay_seconds=delay,
            timeout_seconds=timeout,
        )

        if crawl_res.status is OperationStatus.OK:
            return {"phase": "crawl_report"}

        # Failure: check if repairable
        reason_lower = crawl_res.reason.lower()
        unrepairable = (
            "clear numeric chapter gaps" in reason_lower
            or "catalog-changed" in reason_lower
        )
        if not unrepairable and (
            "profile" in reason_lower
            or "selector" in reason_lower
            or "zero chapters" in reason_lower
            or "catalog" in reason_lower
        ):
            return {"phase": "profile_repair", "error_message": crawl_res.reason}

        return {"status": "blocked", "error_message": crawl_res.reason}

    # 3. Profile Repair Node
    def profile_repair_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        run_id = state["run_id"]
        run_dir = Path(state["run_dir"])

        # Check / reserve attempt in journal
        if journal is None:
            active_journal = AttemptJournal(run_dir / "attempts.json")
        else:
            active_journal = journal

        q_stop = _check_quota_gate("crawl")
        if q_stop is not None:
            return q_stop

        try:
            attempt = active_journal.reserve(run_id, "profile_repair", limit=2)
        except RuntimeError as err:
            return {
                "status": "blocked",
                "error_message": f"profile repair budget exhausted: {err}",
            }

        # Snapshot protected workspace file hashes
        protected_hashes = _compute_crawl_evidence_hashes(
            workspace_root, require_scope=False
        )
        paths = workspace_paths(workspace_root.parent, workspace_root.name)
        if paths.book.is_file():
            protected_hashes["book.yaml"] = sha256_file(paths.book)
        if paths.style.is_file():
            protected_hashes["style.yaml"] = sha256_file(paths.style)
        if paths.state.is_file():
            protected_hashes["state.yaml"] = sha256_file(paths.state)
        if paths.chapters.is_file():
            protected_hashes["chapters.yaml"] = sha256_file(paths.chapters)
        if (paths.root / "crawl-profile.yaml").is_file():
            protected_hashes["crawl-profile.yaml"] = sha256_file(
                paths.root / "crawl-profile.yaml"
            )

        candidate_path = run_dir / f"profile_candidate_{attempt}.yaml"
        metadata = load_yaml_model(paths.book, BookMetadata)

        repair_prompt = _build_profile_repair_prompt(
            metadata,
            str(state.get("error_message", "Selector or index extraction failure")),
            candidate_path,
        )

        # Dispatch agent
        model = (
            resolve_model_for_phase(
                "profile_repair",
                global_model=config.global_model,
                translation_model=config.translation_model,
                escalation_model=config.escalation_model,
            )
            if config
            else None
        )
        res = runner.run_phase(
            phase="profile_repair",
            workspace=workspace_root,
            prompt=repair_prompt,
            model=model,
            timeout_seconds=600,
        )

        res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
        err_text = _combine_error_text(res, res_data)
        is_failed = (
            getattr(res, "timed_out", False)
            or getattr(res, "cancelled", False)
            or (getattr(res, "exit_code", 0) not in (None, 0))
            or res_data.get("status") == "ERROR"
        )
        if is_failed and is_quota_exhaustion_error(err_text):
            _record_harness_invocation(
                "profile_repair",
                res,
                model=model,
                attempt=attempt,
                status="quota_exhausted",
            )
            active_journal.release(run_id, "profile_repair")
            return _handle_reactive_quota_error("crawl", err_text)

        _record_harness_invocation(
            "profile_repair",
            res,
            model=model,
            attempt=attempt,
            status="failed" if is_failed else "completed",
        )

        # Check for unauthorized mutation
        for rel_p, orig_h in protected_hashes.items():
            f_path = paths.root / rel_p
            if f_path.is_file() and sha256_file(f_path) != orig_h:
                return {
                    "status": "blocked",
                    "error_message": f"unauthorized workspace mutation detected in {rel_p} during profile repair",
                }

        if not candidate_path.is_file():
            return {
                "status": "blocked",
                "error_message": f"agent did not generate candidate profile at {candidate_path}",
            }

        # Probe candidate
        probe_res = probe_crawl_profile(workspace_root, candidate_path)
        if probe_res.status is not OperationStatus.OK:
            if active_journal.get_attempts(run_id, "profile_repair") < 2:
                return {
                    "phase": "profile_repair",
                    "profile_repair_attempts": attempt,
                    "error_message": f"candidate profile probe failed: {probe_res.reason}",
                }
            return {
                "status": "blocked",
                "error_message": f"candidate profile probe failed: {probe_res.reason}",
            }

        # Install local override
        install_res = install_local_profile(workspace_root, candidate_path)
        if install_res.status is not OperationStatus.OK:
            return {
                "status": "blocked",
                "error_message": f"failed to install candidate profile: {install_res.reason}",
            }

        # Retry crawl with new local profile
        return {"phase": "crawl", "profile_repair_attempts": attempt}

    # 4. Crawl Report Node
    def crawl_report_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)

        if not paths.chapters.is_file() or not paths.state.is_file():
            return {
                "status": "blocked",
                "error_message": "chapters.yaml or state.yaml missing after crawl",
            }

        catalog = load_yaml_model(paths.chapters, ChapterCatalog)
        if len(catalog.chapters) == 0:
            return {
                "status": "blocked",
                "error_message": "discovered catalog contains zero chapters",
            }

        crawl_rep_path = paths.reports / "crawl.yaml"
        if crawl_rep_path.is_file():
            try:
                report = load_yaml_model(crawl_rep_path, CrawlReport)
            except Exception:
                report = None
        else:
            report = None

        if report is None:
            from dich_truyen_agent.crawl_profiles import load_active_crawl_profile
            from dich_truyen_agent.paths import find_project_root

            metadata = load_yaml_model(paths.book, BookMetadata)
            project_root = find_project_root(workspace_root)
            try:
                profile_source = load_active_crawl_profile(
                    project_root, workspace_root, metadata.source_url
                )
                report = build_crawl_report(
                    workspace_root, profile_source.profile, CrawlSettings()
                )
                atomic_write_yaml(crawl_rep_path, report)
            except Exception as e:
                return {
                    "phase": "profile_repair",
                    "error_message": f"failed to load crawl profile for report: {e}",
                }

        # Check for blockers
        if report.blockers:
            if any(
                "selector" in b.lower() or "ordinal" in b.lower()
                for b in report.blockers
            ):
                return {
                    "phase": "profile_repair",
                    "error_message": f"crawl blockers: {report.blockers}",
                }
            return {
                "status": "blocked",
                "error_message": f"crawl blockers: {report.blockers}",
            }

        if (
            report.scope != ApprovalScope.FULL
            or report.completed_count < report.selected_count
        ):
            return {
                "status": "blocked",
                "error_message": f"incomplete crawl: {report.completed_count}/{report.selected_count} chapters completed",
            }

        if paths.source_scope.is_file():
            try:
                from dich_truyen_agent.scope import load_source_scope

                scope_rec = load_source_scope(paths.source_scope)
                if tracer:
                    tracer.update_scope(
                        source_scope_digest=scope_rec.source_digest,
                        scope_summary=report.scope_summary,
                    )
            except Exception:
                pass

        report_hash = sha256_file(crawl_rep_path)
        evidence_hashes = _compute_crawl_evidence_hashes(workspace_root)
        return {
            "phase": "crawl_decision",
            "approval_report_hash": report_hash,
            "approval_evidence_hashes": evidence_hashes,
        }

    # 5. Crawl Decision Node (auto policy or interrupt)
    def crawl_decision_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)
        crawl_rep_path = paths.reports / "crawl.yaml"
        report = load_yaml_model(crawl_rep_path, CrawlReport)

        report_hash = state.get("approval_report_hash") or sha256_file(crawl_rep_path)
        evidence_hashes = state.get(
            "approval_evidence_hashes"
        ) or _compute_crawl_evidence_hashes(workspace_root)

        auto_approve = config.auto_approve if config else False

        # Auto policy: requires ZERO warnings
        if auto_approve and len(report.warnings) == 0:
            return {
                "pending_approval": None,
                "approval_report_hash": report_hash,
                "approval_evidence_hashes": evidence_hashes,
                "phase": "approve_crawl",
            }

        # Interrupt for manual decision (or when auto policy pauses on warnings)
        interrupt_val = {
            "type": "crawl_approval",
            "report_path": "reports/crawl.yaml",
            "report_hash": report_hash,
            "evidence_hashes": evidence_hashes,
            "warnings": report.warnings,
            "discovered_count": report.discovered_count,
            "completed_count": report.completed_count,
        }

        decision = interrupt(interrupt_val)

        # On resume: verify decision
        approved = False
        if isinstance(decision, bool):
            approved = decision
        elif isinstance(decision, dict):
            approved = bool(decision.get("approved"))
        elif isinstance(decision, str) and decision.lower() in {
            "approve",
            "approved",
            "yes",
        }:
            approved = True

        if not approved:
            return {"status": "blocked", "error_message": "crawl approval rejected"}

        # Verify evidence has not changed while waiting for decision
        current_report_hash = (
            sha256_file(crawl_rep_path) if crawl_rep_path.is_file() else None
        )
        try:
            current_evidence_hashes = _compute_crawl_evidence_hashes(workspace_root)
        except Exception as err:
            return {
                "status": "blocked",
                "pending_approval": None,
                "error_message": f"evidence verification failed: {err}",
            }
        if (
            current_report_hash != report_hash
            or current_evidence_hashes != evidence_hashes
        ):
            return {
                "status": "blocked",
                "pending_approval": None,
                "error_message": "evidence changed while awaiting crawl approval; please re-run to generate fresh report and decision",
            }

        return {
            "pending_approval": None,
            "approval_report_hash": report_hash,
            "phase": "approve_crawl",
        }

    # 6. Approve Crawl Node
    def approve_crawl_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)

        # Check if already approved (skip duplicate write)
        if (
            check_orchestrator_gate(
                workspace_root, CheckpointType.CRAWL_APPROVED
            ).status
            is not OperationStatus.OK
        ):
            report = load_yaml_model(paths.reports / "crawl.yaml", CrawlReport)
            app_res = approve_full_crawl(workspace_root, report)
            if app_res.status is not OperationStatus.OK:
                return {
                    "status": "blocked",
                    "error_message": f"approve_full_crawl failed: {app_res.reason}",
                }

        # Verify gate
        gate_res = check_orchestrator_gate(
            workspace_root, CheckpointType.CRAWL_APPROVED
        )
        if gate_res.status is not OperationStatus.OK:
            return {
                "status": "blocked",
                "error_message": f"crawl gate check failed: {gate_res.reason}",
            }

        if state["stop_after"] == "crawl":
            return {"status": "completed", "phase": "crawl"}

        return {"phase": "metadata"}

    # 7. Metadata Node
    def metadata_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)
        if not paths.book.is_file():
            return {"status": "blocked", "error_message": "book.yaml missing"}
        metadata = load_yaml_model(paths.book, BookMetadata)

        author_unresolved = not metadata.author or metadata.author.strip() in (
            "",
            "Unknown",
        )
        needs_translation = (
            not metadata.translated_title
            or author_unresolved
            or not metadata.translated_author
        )
        if needs_translation:
            q_stop = _check_quota_gate("metadata")
            if q_stop is not None:
                return q_stop

            model = (
                resolve_model_for_phase(
                    "metadata_translation",
                    global_model=config.global_model,
                    translation_model=config.translation_model,
                    escalation_model=config.escalation_model,
                )
                if config
                else None
            )

            project_root = find_project_root(workspace_root)
            intro_file = paths.reports / "catalog_intro.txt"
            prompt = _build_metadata_prompt(
                project_root,
                metadata,
                paths.book,
                author_unresolved,
                intro_file,
            )
            res = runner.run_phase(
                phase="metadata_translation",
                workspace=workspace_root,
                prompt=prompt,
                model=model,
                timeout_seconds=600,
            )
            res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
            err_text = _combine_error_text(res, res_data)
            is_failed = (
                getattr(res, "timed_out", False)
                or getattr(res, "cancelled", False)
                or (getattr(res, "exit_code", 0) not in (None, 0))
                or res_data.get("status") == "ERROR"
            )
            if is_failed and is_quota_exhaustion_error(err_text):
                _record_harness_invocation(
                    "metadata_translation",
                    res,
                    model=model,
                    status="quota_exhausted",
                )
                return _handle_reactive_quota_error("metadata", err_text)

            _record_harness_invocation(
                "metadata_translation",
                res,
                model=model,
                status="failed" if is_failed else "completed",
            )

            # Recheck metadata
            try:
                metadata = load_yaml_model(paths.book, BookMetadata)
            except Exception as e:
                return {
                    "status": "blocked",
                    "error_message": f"failed to reload book.yaml after metadata translation: {e}",
                }
            if not metadata.translated_title:
                return {
                    "status": "blocked",
                    "error_message": "metadata translation failed: translated_title is empty",
                }

        if state["stop_after"] == "metadata":
            return {"status": "completed", "phase": "metadata"}
        return {"phase": "translate"}

    # 8. Translate Node
    def translate_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)
        project_root = find_project_root(workspace_root)
        run_id = state["run_id"]
        run_dir = Path(state["run_dir"])

        effective_config = config
        if effective_config is not None and effective_config.engine == "auto":
            from dich_truyen_agent.orchestrator.book_router import (
                build_auto_routing_context,
                resolve_translation_route,
            )
            from dich_truyen_agent.orchestrator.routing_store import RoutingStore

            store = RoutingStore(run_dir)
            scope_digest = (
                sha256_file(paths.source_scope)
                if paths.source_scope.is_file()
                else (sha256_file(paths.chapters) if paths.chapters.is_file() else "")
            )
            auto_ctx = build_auto_routing_context(
                workspace_root,
                state,
                effective_config,
                store=store,
                scope_digest=scope_digest,
                runner=runner,
                quota_guard=active_quota_guard,
                tracer=tracer,
            )
            route_res = resolve_translation_route(state, effective_config, auto_ctx)
            if scope_digest and store.load(scope_digest).get("effective_engine"):
                store.write_projections(workspace_root, scope_digest)
            if route_res["status"] != "ok":
                return {
                    "status": route_res["status"],
                    "error_code": route_res.get("error_code"),
                    "error_message": route_res.get("error_message")
                    or f"Auto routing stopped in {route_res.get('routing_phase')}",
                    "effective_engine": None,
                    "routing_epoch": route_res.get("routing_epoch", 0),
                    "routing_phase": route_res.get("routing_phase"),
                }
            chosen_engine = route_res["effective_engine"]
            if chosen_engine == "hybrid":
                from dich_truyen_agent.orchestrator.models import (
                    QUALITY_REVISIONS,
                    SUPPORTED_EASY_REVISIONS,
                )

                target_profile = route_res.get("hybrid_quality_profile") or "easy"
                target_revision = (
                    effective_config.hybrid_quality_revision
                    if target_profile == "easy"
                    and effective_config.hybrid_quality_revision
                    in SUPPORTED_EASY_REVISIONS
                    else (
                        QUALITY_REVISIONS["easy"]
                        if target_profile == "easy"
                        else effective_config.hybrid_quality_revision
                    )
                )
                if (
                    effective_config.hybrid_quality_profile != target_profile
                    or effective_config.hybrid_quality_revision != target_revision
                ):
                    effective_config = effective_config.model_copy(
                        update={
                            "hybrid_quality_profile": target_profile,
                            "hybrid_quality_revision": target_revision,
                        }
                    )
        else:
            chosen_engine = (
                effective_config.engine if effective_config is not None else "agy"
            )

        if effective_config is not None and chosen_engine == "hybrid":
            from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
            from dich_truyen_agent.orchestrator.routing_store import RoutingStore
            from dich_truyen_agent.orchestrator.streaming_qa import (
                StreamingEasyQACoordinator,
                should_enable_streaming_qa,
            )

            active_j = journal or AttemptJournal(run_dir / "attempts.json")
            active_tracer = tracer or ActivityTracer(
                run_dir,
                RunSummary(
                    run_id=run_id,
                    start_at=config.start_at,
                    stop_after=config.stop_after,
                    selected_span=(config.start_at, config.stop_after),
                    current_phase="translate",
                    requested_formats=config.formats,
                ),
            )
            streaming_qa_coordinator = None
            is_easy_managed = effective_config.hybrid_quality_profile == "easy"
            if should_enable_streaming_qa(
                effective_config,
                is_easy_managed=is_easy_managed,
                agy_runner=runner,
            ):
                qa_store = RoutingStore(run_dir)
                qa_scope_digest = (
                    sha256_file(paths.source_scope)
                    if paths.source_scope.is_file()
                    else (
                        sha256_file(paths.chapters) if paths.chapters.is_file() else ""
                    )
                )
                style_name = ""
                tone = ""
                if paths.style.is_file():
                    try:
                        st_y = yaml.safe_load(paths.style.read_text(encoding="utf-8"))
                        if isinstance(st_y, dict):
                            style_name = str(st_y.get("name") or "")
                            tone = str(st_y.get("tone") or "")
                    except Exception:
                        style_name = ""
                        tone = ""
                esc_model = (
                    getattr(effective_config, "escalation_model", None)
                    or "gemini-4-neon-medium"
                )
                streaming_qa_coordinator = StreamingEasyQACoordinator(
                    workspace_root=workspace_root,
                    run_dir=run_dir,
                    store=qa_store,
                    scope_digest=qa_scope_digest,
                    epoch=int(state.get("routing_epoch", 0)),
                    agy_batch_call=make_agy_qa_batch_callable(
                        runner=runner,
                        workspace_root=workspace_root,
                        run_id=run_id,
                        run_dir=run_dir,
                        quota_guard=active_quota_guard,
                        auto_wait_5h=bool(
                            getattr(effective_config, "quota_auto_wait_5h", True)
                        ),
                    ),
                    model=esc_model,
                    style_name=style_name,
                    tone=tone,
                    tracer=active_tracer,
                )
            hybrid_pipe = (hybrid_factory or HybridTranslationPipeline)(
                config=effective_config,
                workspace_root=workspace_root,
                run_dir=run_dir,
                tracer=active_tracer,
                journal=active_j,
                agy_runner=runner,
                quota_guard=active_quota_guard,
                observer=hybrid_observer,
                streaming_qa_coordinator=streaming_qa_coordinator,
            )
            return hybrid_pipe.run_translation_loop()

        if journal is None:
            active_journal = AttemptJournal(run_dir / "attempts.json")
        else:
            active_journal = journal

        try:
            snapshot_interval = TranslationSettings(
                _env_file=project_root / ".env"
            ).glossary_snapshot_interval
        except Exception:
            snapshot_interval = 50

        explicit_batch_size = config.batch_size if config else None
        max_chapter_attempts = config.max_chapter_attempts if config else 3
        floor_5h = (
            active_quota_guard.floor_5h
            if active_quota_guard is not None
            else (config.quota_floor_5h if config else 0.10)
        )
        floor_weekly = (
            active_quota_guard.floor_weekly
            if active_quota_guard is not None
            else (config.quota_floor_weekly if config else 0.10)
        )
        translated_in_batch = 0
        batch_quota_checked = False
        last_chapter_id: int | None = None

        supports_stream = hasattr(runner, "open_translation_session")
        session: Any = None
        session_model: str | None = None
        session_turns = 0
        controller = AdaptiveSessionController()
        session_glossary_baseline: GlossaryBaselineSnapshot | None = None
        session_glossary_files: list[Path] = []

        def _close_session() -> None:
            nonlocal session, session_model, session_turns, session_glossary_baseline
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
                session = None
            session_model = None
            session_turns = 0
            controller.reset()
            session_glossary_baseline = None
            for gl_path in session_glossary_files:
                _unlink_if_exists(gl_path)
            session_glossary_files.clear()

        try:
            while True:
                # 1. First recover any pending promotion journal from a prior interrupted write
                catalog = load_yaml_model(paths.chapters, ChapterCatalog)
                for ch in catalog.chapters:
                    j_file = paths.reports / f"promotion-journal-{ch.chapter_id}.yaml"
                    if j_file.is_file():
                        rec_res = recover_chapter_promotion(
                            workspace_root, ch.chapter_id
                        )
                        if rec_res.status is not OperationStatus.OK:
                            return {
                                "status": "blocked",
                                "error_message": f"promotion recovery failed for chapter {ch.chapter_id}: {rec_res.reason}",
                            }

                # 2. Get next translation work item
                work_res = next_translation_work_item(
                    workspace_root,
                    run_id=run_id,
                    attempt=1,
                    include_glossary_context=False,
                )
                if work_res.status is not OperationStatus.OK:
                    return {"status": "blocked", "error_message": work_res.reason}

                work_data = work_res.data
                if work_data.get("state") == "completed":
                    if state["stop_after"] == "translate":
                        return {"status": "completed", "phase": "translate"}
                    return {"phase": "qa"}

                chapter_id = work_data.get("chapter_id")
                if chapter_id is None:
                    return {
                        "status": "blocked",
                        "error_message": "no chapter_id in next translation work item",
                    }

                bstate = load_yaml_model(paths.state, BookState)

                # Predecessor check: strictly enforce valid completed predecessor for chapter > 1
                if chapter_id > 1:
                    if work_data.get("is_fallback"):
                        return {
                            "status": "blocked",
                            "error_message": f"missing predecessor translation context for chapter {chapter_id}",
                        }
                    prev_path_str = work_data.get("prev_translation_path")
                    if not prev_path_str or not Path(prev_path_str).is_file():
                        return {
                            "status": "blocked",
                            "error_message": f"predecessor translation file missing for chapter {chapter_id}: {prev_path_str}",
                        }
                    prev_ch = next(
                        (c for c in bstate.chapters if c.chapter_id == chapter_id - 1),
                        None,
                    )
                    if (
                        not prev_ch
                        or prev_ch.translation.status is not StageStatus.COMPLETED
                    ):
                        return {
                            "status": "blocked",
                            "error_message": f"preceding chapter {chapter_id - 1} translation status is not COMPLETED in state.yaml",
                        }
                    if sha256_file(Path(prev_path_str)) != prev_ch.translation.sha256:
                        return {
                            "status": "blocked",
                            "error_message": f"predecessor translation hash mismatch for chapter {chapter_id - 1}",
                        }

                raw_path = Path(work_data["raw_path"])
                raw_cjk = (
                    count_cjk_chars(raw_path.read_text(encoding="utf-8"))
                    if raw_path.is_file()
                    else 0
                )
                generic_ctx_file = (
                    paths.staging / f"chuong-{chapter_id:04d}-glossary-context.yaml"
                )
                generic_tail_file = (
                    paths.staging / f"chuong-{chapter_id:04d}-prev-tail.txt"
                )

                # Adaptive / fixed session rotation check before reserving next chapter
                should_rotate = (
                    translated_in_batch >= explicit_batch_size
                    if explicit_batch_size is not None
                    else (
                        controller.session_turns > 0
                        and controller.should_rotate_before_next(raw_cjk)
                    )
                )
                if should_rotate:
                    _unlink_if_exists(generic_ctx_file)
                    _unlink_if_exists(generic_tail_file)
                    _close_session()
                    return {
                        "phase": "translate",
                        "batch_index": state.get("batch_index", 0) + 1,
                        "current_chapter_id": last_chapter_id,
                    }

                # Pre-batch and mid-session zero-token Ultra quota probe (keep healthy session open)
                initial_model = (
                    resolve_model_for_phase(
                        "chapter_translation",
                        global_model=config.global_model,
                        translation_model=config.translation_model,
                        escalation_model=config.escalation_model,
                        fallback_model=config.fallback_model,
                        chapter_id=chapter_id,
                        attempt=1,
                        seed_chapters=config.seed_chapters,
                    )
                    if config
                    else None
                )
                if not batch_quota_checked:
                    batch_quota_checked = True
                    q_stop = _check_quota_gate("translate", model=initial_model)
                    if q_stop is not None:
                        _unlink_if_exists(generic_ctx_file)
                        _unlink_if_exists(generic_tail_file)
                        _close_session()
                        return q_stop
                elif (
                    active_quota_guard is not None
                    and controller.session_turns > 0
                    and should_probe_quota_mid_session(
                        last_quota_snapshot,
                        last_probe_mono=last_quota_probe_mono,
                        now_mono=time.monotonic(),
                        floor_5h=floor_5h,
                        floor_weekly=floor_weekly,
                    )
                ):
                    q_stop = _check_quota_gate("translate", model=initial_model)
                    if q_stop is not None:
                        _unlink_if_exists(generic_ctx_file)
                        _unlink_if_exists(generic_tail_file)
                        _close_session()
                        return q_stop

                # 3. Translation attempt loop (up to max_chapter_attempts with bounded retry)
                chapter_promoted = False
                last_err: str | None = None
                last_failure_kind: str | None = None
                force_fallback_for_chapter = False
                expected_trans_shas = _build_translation_sha_map(catalog, bstate)

                def _resolve_retry_feedback(
                    diag_text: str, active_model: str | None, fallback_err: str
                ) -> str:
                    nonlocal force_fallback_for_chapter
                    if (
                        is_recitation_or_copyright_block(diag_text)
                        and config
                        and config.fallback_model
                        and active_model != config.fallback_model
                    ):
                        force_fallback_for_chapter = True
                        return (
                            "Previous attempt did not produce the staged translation file; "
                            "translate the full chapter faithfully into staged_txt and staged_yaml."
                        )
                    return fallback_err

                def _int_or_none(v: Any) -> int | None:
                    return v if isinstance(v, int) and not isinstance(v, bool) else None

                def _is_failed_turn(turn_res: Any, turn_data: dict[str, Any]) -> bool:
                    return (
                        getattr(turn_res, "timed_out", False)
                        or getattr(turn_res, "cancelled", False)
                        or (getattr(turn_res, "exit_code", 0) not in (None, 0))
                        or turn_data.get("status") == "ERROR"
                    )

                def _record_turn_telemetry(
                    turn_res: Any, turn_data: dict[str, Any], turn_cjk: int
                ) -> None:
                    usage_val = (
                        turn_data.get("usage")
                        if isinstance(turn_data.get("usage"), dict)
                        else None
                    )
                    step_val = _int_or_none(turn_data.get("step_count"))
                    if step_val is None:
                        step_val = _int_or_none(getattr(turn_res, "step_count", None))
                    controller.record_turn(
                        turn_cjk,
                        usage=usage_val,
                        step_count=step_val,
                        llm_call_count=_int_or_none(turn_data.get("llm_call_count")),
                        context_tokens=_int_or_none(turn_data.get("context_tokens")),
                    )

                def _check_protected_mutations(
                    protected_hashes: dict[str, str | None],
                    pre_trans_stats: dict[str, tuple[int, int]],
                ) -> dict[str, Any] | None:
                    for rel_p, orig_h in protected_hashes.items():
                        f_path = paths.root / rel_p
                        curr_h = sha256_file(f_path) if f_path.is_file() else None
                        if curr_h != orig_h:
                            _close_session()
                            return {
                                "status": "blocked",
                                "error_message": f"unauthorized workspace mutation detected in {rel_p} during translation",
                            }
                    post_trans_stats = _snapshot_dir_stats(paths.translations, ".txt")
                    mutated_rel = _find_mutated_translation(
                        paths.translations,
                        pre_trans_stats,
                        post_trans_stats,
                        expected_trans_shas,
                    )
                    if mutated_rel is not None:
                        _close_session()
                        return {
                            "status": "blocked",
                            "error_message": f"unauthorized workspace mutation detected in {mutated_rel} during translation",
                        }
                    return None

                while not chapter_promoted:
                    try:
                        attempt = active_journal.reserve(
                            run_id,
                            f"chapter_{chapter_id}",
                            limit=max_chapter_attempts,
                        )
                    except RuntimeError as err:
                        return {
                            "status": "blocked",
                            "error_message": f"chapter {chapter_id} retry budget exhausted: {err}",
                        }

                    staged_txt, staged_yaml = get_staging_paths(
                        paths, chapter_id, run_id=run_id, attempt=attempt
                    )
                    staged_txt.parent.mkdir(parents=True, exist_ok=True)
                    surgical_repairs_used = 0

                    # Full SHA-256 on the 4 small root YAMLs + O(1) scandir stat guard on translations/*.txt
                    protected_hashes = {
                        "book.yaml": sha256_file(paths.book)
                        if paths.book.is_file()
                        else None,
                        "chapters.yaml": sha256_file(paths.chapters)
                        if paths.chapters.is_file()
                        else None,
                        "state.yaml": sha256_file(paths.state)
                        if paths.state.is_file()
                        else None,
                        "style.yaml": sha256_file(paths.style)
                        if paths.style.is_file()
                        else None,
                    }
                    pre_trans_stats = _snapshot_dir_stats(paths.translations, ".txt")

                    model = (
                        resolve_model_for_phase(
                            "chapter_translation",
                            global_model=config.global_model,
                            translation_model=config.translation_model,
                            escalation_model=config.escalation_model,
                            fallback_model=config.fallback_model,
                            chapter_id=chapter_id,
                            attempt=attempt,
                            seed_chapters=config.seed_chapters,
                            force_fallback=force_fallback_for_chapter,
                            prefer_global_on_final_retry=(
                                last_failure_kind == "promote_failed"
                            ),
                        )
                        if config
                        else None
                    )
                    if is_third_party_model(model):
                        q_stop = _check_quota_gate("translate", model=model)
                        if q_stop is not None:
                            active_journal.release(run_id, f"chapter_{chapter_id}")
                            _close_session()
                            return q_stop
                    timeout = config.translation_timeout_seconds if config else 1800

                    def _handle_attempt_failure(
                        turn_res: Any,
                        *,
                        status: str,
                        reason: str,
                        diag_text: str,
                        block_prefix: str,
                        surgical_repairs: int = 0,
                        check_journal: bool = False,
                    ) -> dict[str, Any] | None:
                        nonlocal last_failure_kind, last_err
                        _close_session()
                        _record_harness_invocation(
                            "chapter_translation",
                            turn_res,
                            model=model,
                            chapter_id=chapter_id,
                            attempt=attempt,
                            status=status,
                            failure_reason=reason,
                            surgical_repairs=surgical_repairs,
                        )
                        last_failure_kind = status
                        last_err = _resolve_retry_feedback(diag_text, model, reason)
                        j_exists = (
                            check_journal
                            and (
                                paths.reports / f"promotion-journal-{chapter_id}.yaml"
                            ).is_file()
                        )
                        if (
                            not j_exists
                            and active_journal.get_attempts(
                                run_id, f"chapter_{chapter_id}"
                            )
                            < max_chapter_attempts
                        ):
                            return None
                        return {
                            "status": "blocked",
                            "error_message": f"{block_prefix}: {last_err}",
                        }

                    prompt_work = dict(work_data)
                    next_baseline: GlossaryBaselineSnapshot | None = None

                    if supports_stream:
                        if attempt >= 2 or (
                            session is not None and model != session_model
                        ):
                            _close_session()
                        if session is None:
                            session = runner.open_translation_session(
                                workspace=workspace_root,
                                model=model,
                                run_id=run_id,
                                timeout_seconds=timeout,
                            )
                            session_model = model
                            session_turns = 0

                    is_warm_turn = supports_stream and session_turns >= 1
                    if not is_warm_turn:
                        if attempt >= 2:
                            window_raw_paths = [raw_path]
                            sess_gl_path, next_baseline, gl_chars = (
                                write_session_glossary_context(
                                    workspace_root,
                                    chapter_id,
                                    window_raw_paths,
                                    max_opening_terms=0,
                                )
                            )
                        else:
                            window_raw_paths = _plan_session_window_raw_paths(
                                paths,
                                catalog,
                                bstate,
                                start_chapter_id=chapter_id,
                                start_raw_path=raw_path,
                                start_raw_cjk=raw_cjk,
                                active_model=model,
                                config=config,
                                controller=controller,
                                supports_stream=supports_stream,
                                explicit_batch_size=explicit_batch_size,
                            )
                            sess_gl_path, next_baseline, gl_chars = (
                                write_session_glossary_context(
                                    workspace_root, chapter_id, window_raw_paths
                                )
                            )
                        session_glossary_files.append(sess_gl_path)
                        controller.adjust_base_glossary(gl_chars)
                        prompt_work["glossary_context_path"] = str(
                            sess_gl_path.resolve()
                        )
                        _unlink_if_exists(generic_ctx_file)

                        prev_path_val = work_data.get("prev_translation_path")
                        if chapter_id > 1 and prev_path_val:
                            tail_path = _write_prev_tail_excerpt(
                                paths,
                                chapter_id,
                                Path(prev_path_val),
                                max_chars=3000,
                            )
                            prompt_work["prev_tail_path"] = str(tail_path.resolve())
                    else:
                        delta_path, next_baseline = write_delta_glossary_context(
                            workspace_root,
                            chapter_id,
                            raw_path,
                            session_glossary_baseline or {},
                        )
                        if delta_path is not None:
                            session_glossary_files.append(delta_path)
                            prompt_work["glossary_context_path"] = str(
                                delta_path.resolve()
                            )
                        else:
                            prompt_work["glossary_context_path"] = None
                        prompt_work["prev_tail_path"] = None
                        _unlink_if_exists(generic_ctx_file)
                        _unlink_if_exists(generic_tail_file)

                    prompt = _build_translation_prompt(
                        project_root,
                        chapter_id,
                        prompt_work,
                        staged_txt,
                        staged_yaml,
                        include_persona=(not is_warm_turn),
                        last_err=last_err,
                    )
                    if supports_stream:
                        res = session.send_turn(prompt, timeout_seconds=timeout)
                        session_turns += 1
                    else:
                        res = runner.run_phase(
                            phase="chapter_translation",
                            workspace=workspace_root,
                            prompt=prompt,
                            model=model,
                            timeout_seconds=timeout,
                        )

                    mut_err = _check_protected_mutations(
                        protected_hashes, pre_trans_stats
                    )
                    if mut_err is not None:
                        return mut_err

                    res_data = (
                        res.data if isinstance(getattr(res, "data", None), dict) else {}
                    )
                    err_text = _combine_error_text(res, res_data)
                    is_failed_turn = _is_failed_turn(res, res_data)

                    if is_failed_turn and is_quota_exhaustion_error(err_text):
                        _close_session()
                        _record_harness_invocation(
                            "chapter_translation",
                            res,
                            model=model,
                            chapter_id=chapter_id,
                            attempt=attempt,
                            status="quota_exhausted",
                            failure_reason=err_text,
                        )
                        active_journal.release(run_id, f"chapter_{chapter_id}")
                        return _handle_reactive_quota_error("translate", err_text)

                    if is_failed_turn:
                        default_err = (
                            err_text
                            or f"turn failed (exit_code={getattr(res, 'exit_code', None)}, timed_out={getattr(res, 'timed_out', False)})"
                        )
                        diag_text = "\n".join(
                            p
                            for p in (err_text, str(res_data.get("response") or ""))
                            if p
                        )
                        blocked = _handle_attempt_failure(
                            res,
                            status="failed",
                            reason=default_err,
                            diag_text=diag_text,
                            block_prefix=f"chapter {chapter_id} execution failed",
                        )
                        if blocked is not None:
                            return blocked
                        continue

                    # Verify staging + pre-check glossary consistency for surgical eligibility
                    verify_res = verify_staged_chapter(
                        workspace_root,
                        chapter_id,
                        run_id=run_id,
                        attempt=attempt,
                        staged_txt_path=staged_txt,
                    )
                    issues_by_line: dict[int, tuple[str, list[str]]] = {}
                    repair_reasons: list[str] = []
                    initial_failure_kind = "verify_failed"
                    proposals: dict[str, GlossaryTerm] | None = None

                    if verify_res.status is not OperationStatus.OK:
                        v_data = (
                            verify_res.data if isinstance(verify_res.data, dict) else {}
                        )
                        cjk_count = int(v_data.get("cjk_char_count") or 0)
                        can_repair_cjk = (
                            supports_stream
                            and session is not None
                            and surgical_repairs_used == 0
                            and v_data.get("error_kind") == "cjk_residue"
                            and 1 <= cjk_count <= 5
                            and v_data.get("length_ratio_ok") is True
                            and bool(v_data.get("bad_lines"))
                        )
                        if not can_repair_cjk:
                            diag_text = "\n".join(
                                p
                                for p in (
                                    verify_res.reason,
                                    err_text,
                                    str(res_data.get("response") or ""),
                                )
                                if p
                            )
                            blocked = _handle_attempt_failure(
                                res,
                                status="verify_failed",
                                reason=verify_res.reason,
                                diag_text=diag_text,
                                block_prefix=f"chapter {chapter_id} staging verification failed",
                            )
                            if blocked is not None:
                                return blocked
                            continue

                        proposals, yaml_err = _load_staged_proposals_for_check(
                            staged_yaml, chapter_id
                        )
                        if yaml_err is not None:
                            bounded_v = (
                                format_bounded_failure_reason(verify_res.reason)
                                or verify_res.reason
                            )
                            combined_reason = f"{bounded_v}; {yaml_err}"
                            blocked = _handle_attempt_failure(
                                res,
                                status="verify_failed",
                                reason=combined_reason,
                                diag_text=combined_reason,
                                block_prefix=f"chapter {chapter_id} staging verification failed",
                            )
                            if blocked is not None:
                                return blocked
                            continue

                        staged_text = staged_txt.read_text(encoding="utf-8")
                        staged_lines = staged_text.splitlines()
                        glossary_res = validate_staged_glossary_consistency(
                            workspace_root,
                            chapter_id,
                            proposals or {},
                            staged_text,
                            raw_path,
                        )
                        issues_by_line = _collect_surgical_line_issues(
                            verify_res, glossary_res, staged_lines
                        )
                        if not issues_by_line:
                            blocked = _handle_attempt_failure(
                                res,
                                status="verify_failed",
                                reason=verify_res.reason,
                                diag_text=verify_res.reason,
                                block_prefix=f"chapter {chapter_id} staging verification failed",
                            )
                            if blocked is not None:
                                return blocked
                            continue
                        if verify_res.reason:
                            repair_reasons.append(
                                format_bounded_failure_reason(verify_res.reason)
                                or verify_res.reason
                            )
                        if (
                            glossary_res.status is not OperationStatus.OK
                            and glossary_res.reason
                        ):
                            repair_reasons.append(
                                format_bounded_failure_reason(glossary_res.reason)
                                or glossary_res.reason
                            )
                        initial_failure_kind = "verify_failed"
                    else:
                        proposals, yaml_err = _load_staged_proposals_for_check(
                            staged_yaml, chapter_id
                        )
                        if yaml_err is not None:
                            blocked = _handle_attempt_failure(
                                res,
                                status="promote_failed",
                                reason=yaml_err,
                                diag_text=yaml_err,
                                block_prefix=f"chapter {chapter_id} promotion failed",
                            )
                            if blocked is not None:
                                return blocked
                            continue

                        staged_text = staged_txt.read_text(encoding="utf-8")
                        staged_lines = staged_text.splitlines()
                        glossary_res = validate_staged_glossary_consistency(
                            workspace_root,
                            chapter_id,
                            proposals or {},
                            staged_text,
                            raw_path,
                        )
                        if glossary_res.status is not OperationStatus.OK:
                            g_data = (
                                glossary_res.data
                                if isinstance(glossary_res.data, dict)
                                else {}
                            )
                            issues_by_line = _collect_surgical_line_issues(
                                None, glossary_res, staged_lines
                            )
                            if not issues_by_line and not g_data.get(
                                "rejected_alias_usages"
                            ):
                                # Zero-LLM-turn deterministic staged_yaml reconciliation
                                reconcile_staged_proposals_yaml(
                                    staged_yaml, workspace_root
                                )
                            elif (
                                issues_by_line
                                and supports_stream
                                and session is not None
                                and surgical_repairs_used == 0
                            ):
                                if glossary_res.reason:
                                    repair_reasons.append(
                                        format_bounded_failure_reason(
                                            glossary_res.reason
                                        )
                                        or glossary_res.reason
                                    )
                                initial_failure_kind = "promote_failed"
                            else:
                                blocked = _handle_attempt_failure(
                                    res,
                                    status="promote_failed",
                                    reason=glossary_res.reason,
                                    diag_text=glossary_res.reason,
                                    block_prefix=f"chapter {chapter_id} promotion failed",
                                )
                                if blocked is not None:
                                    return blocked
                                continue

                    # Execute max-1 in-session JSON line-patch surgical repair when line patches needed
                    active_res = res
                    active_res_data = res_data
                    if issues_by_line:
                        pre_patch_proposals = proposals or {}
                        repair_reason = (
                            "; ".join(repair_reasons) or "surgical repair requested"
                        )
                        _record_turn_telemetry(res, res_data, raw_cjk)
                        _record_harness_invocation(
                            "chapter_translation",
                            res,
                            model=model,
                            chapter_id=chapter_id,
                            attempt=attempt,
                            status="repair_requested",
                            failure_reason=repair_reason,
                        )

                        surgical_prompt = _build_surgical_repair_prompt(
                            chapter_id, issues_by_line
                        )
                        patch_res = session.send_turn(
                            surgical_prompt, timeout_seconds=min(timeout, 300)
                        )
                        session_turns += 1
                        surgical_repairs_used = 1

                        mut_err = _check_protected_mutations(
                            protected_hashes, pre_trans_stats
                        )
                        if mut_err is not None:
                            return mut_err

                        patch_data = (
                            patch_res.data
                            if isinstance(getattr(patch_res, "data", None), dict)
                            else {}
                        )
                        patch_err_text = _combine_error_text(patch_res, patch_data)
                        if _is_failed_turn(patch_res, patch_data):
                            if is_quota_exhaustion_error(patch_err_text):
                                _close_session()
                                _record_harness_invocation(
                                    "chapter_translation",
                                    patch_res,
                                    model=model,
                                    chapter_id=chapter_id,
                                    attempt=attempt,
                                    status="quota_exhausted",
                                    failure_reason=patch_err_text,
                                    surgical_repairs=1,
                                )
                                active_journal.release(run_id, f"chapter_{chapter_id}")
                                return _handle_reactive_quota_error(
                                    "translate", patch_err_text
                                )
                            patch_fail_reason = (
                                patch_err_text
                                or f"surgical repair turn failed (exit_code={getattr(patch_res, 'exit_code', None)}, timed_out={getattr(patch_res, 'timed_out', False)})"
                            )
                            patch_diag = "\n".join(
                                p
                                for p in (
                                    patch_err_text,
                                    str(patch_data.get("response") or ""),
                                )
                                if p
                            )
                            blocked = _handle_attempt_failure(
                                patch_res,
                                status=initial_failure_kind,
                                reason=patch_fail_reason,
                                diag_text=patch_diag,
                                block_prefix=f"chapter {chapter_id} surgical repair failed",
                                surgical_repairs=1,
                            )
                            if blocked is not None:
                                return blocked
                            continue

                        patch_apply_res = _parse_and_apply_surgical_line_patch(
                            staged_txt,
                            str(patch_data.get("response") or ""),
                            expected_chapter_id=chapter_id,
                            allowed_lines=set(issues_by_line.keys()),
                        )
                        if patch_apply_res.status is not OperationStatus.OK:
                            combined_patch_err = (
                                f"{repair_reason} ({patch_apply_res.reason})"
                            )
                            blocked = _handle_attempt_failure(
                                patch_res,
                                status=initial_failure_kind,
                                reason=combined_patch_err,
                                diag_text=combined_patch_err,
                                block_prefix=f"chapter {chapter_id} surgical repair failed",
                                surgical_repairs=1,
                            )
                            if blocked is not None:
                                return blocked
                            continue

                        # Confirm patched staged_txt no longer retains conflicted phrases or rejected aliases
                        # before reconciling staged_yaml (which strips conflicting proposals).
                        patched_text = staged_txt.read_text(encoding="utf-8")
                        patched_lines = patched_text.splitlines()
                        post_glossary_res = validate_staged_glossary_consistency(
                            workspace_root,
                            chapter_id,
                            pre_patch_proposals,
                            patched_text,
                            raw_path,
                        )
                        if post_glossary_res.status is not OperationStatus.OK:
                            post_g_data = (
                                post_glossary_res.data
                                if isinstance(post_glossary_res.data, dict)
                                else {}
                            )
                            if _collect_surgical_line_issues(
                                None, post_glossary_res, patched_lines
                            ) or post_g_data.get("rejected_alias_usages"):
                                blocked = _handle_attempt_failure(
                                    patch_res,
                                    status="promote_failed",
                                    reason=post_glossary_res.reason,
                                    diag_text=post_glossary_res.reason,
                                    block_prefix=f"chapter {chapter_id} promotion failed",
                                    surgical_repairs=1,
                                )
                                if blocked is not None:
                                    return blocked
                                continue

                        reconcile_staged_proposals_yaml(staged_yaml, workspace_root)
                        verify_res = verify_staged_chapter(
                            workspace_root,
                            chapter_id,
                            run_id=run_id,
                            attempt=attempt,
                            staged_txt_path=staged_txt,
                        )
                        if verify_res.status is not OperationStatus.OK:
                            blocked = _handle_attempt_failure(
                                patch_res,
                                status="verify_failed",
                                reason=verify_res.reason,
                                diag_text=verify_res.reason,
                                block_prefix=f"chapter {chapter_id} staging verification failed",
                                surgical_repairs=1,
                            )
                            if blocked is not None:
                                return blocked
                            continue

                        active_res = patch_res
                        active_res_data = patch_data

                    # Promote
                    prom_res = promote_chapter_translation(
                        workspace_root,
                        chapter_id,
                        run_id=run_id,
                        attempt=attempt,
                        staged_txt_path=staged_txt,
                        staged_yaml_path=staged_yaml,
                        snapshot_interval=snapshot_interval,
                    )
                    if prom_res.status is not OperationStatus.OK:
                        blocked = _handle_attempt_failure(
                            active_res,
                            status="promote_failed",
                            reason=prom_res.reason,
                            diag_text=prom_res.reason,
                            block_prefix=f"chapter {chapter_id} promotion failed",
                            surgical_repairs=surgical_repairs_used,
                            check_journal=True,
                        )
                        if blocked is not None:
                            return blocked
                        continue

                    chapter_promoted = True
                    translated_in_batch += 1
                    last_chapter_id = chapter_id
                    if supports_stream:
                        session_glossary_baseline = next_baseline
                    _record_turn_telemetry(
                        active_res,
                        active_res_data,
                        0 if surgical_repairs_used > 0 else raw_cjk,
                    )
                    _unlink_if_exists(generic_ctx_file)
                    _unlink_if_exists(generic_tail_file)
                    session_glossary_files[:] = [
                        p for p in session_glossary_files if p.is_file()
                    ]
                    _record_harness_invocation(
                        "chapter_translation",
                        active_res,
                        model=model,
                        chapter_id=chapter_id,
                        attempt=attempt,
                        status="promoted",
                        surgical_repairs=surgical_repairs_used,
                    )

                if (
                    explicit_batch_size is not None
                    and translated_in_batch >= explicit_batch_size
                ):
                    _close_session()
                    break

            # Batch completed: check if more chapters remain
            work_res = next_translation_work_item(
                workspace_root,
                run_id=run_id,
                attempt=1,
                include_glossary_context=False,
            )
            if (
                work_res.status is OperationStatus.OK
                and work_res.data.get("state") == "completed"
            ):
                if state["stop_after"] == "translate":
                    return {"status": "completed", "phase": "translate"}
                return {"phase": "qa"}

            # More chapters remain: yield checkpoint to LangGraph and continue in next batch
            return {
                "phase": "translate",
                "batch_index": state.get("batch_index", 0) + 1,
                "current_chapter_id": last_chapter_id,
            }
        finally:
            _close_session()

    # 9. QA Node
    def qa_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)

        # First check whether the existing qa-approved gate is current
        qa_gate = check_orchestrator_gate(workspace_root, CheckpointType.QA_APPROVED)
        if qa_gate.status is OperationStatus.OK:
            if state["stop_after"] == "qa":
                return {"status": "completed", "phase": "qa"}
            return {"phase": "export"}

        # Run deterministic QA check
        qa_rep_path = paths.reports / "qa-report.yaml"
        report = run_qa_check(workspace_root)
        atomic_write_yaml(qa_rep_path, report)
        if tracer:
            tracer.add_report_path("reports/qa-report.yaml")

        # Optional v2.12 bounded final QA repair (only for easy/auto or explicit manifest)
        qa_repair_mode = getattr(config, "qa_repair", None) if config else None
        qa_manifest = getattr(config, "qa_repair_manifest", None) if config else None
        cur_book_state = (
            load_yaml_model(paths.state, BookState) if paths.state.is_file() else None
        )
        is_easy_managed = bool(
            (cur_book_state and cur_book_state.easy_revision_managed)
            or (
                config
                and (
                    getattr(config, "hybrid_quality_profile", None) == "easy"
                    or getattr(config, "engine", None) == "auto"
                )
            )
        )
        effective_qa_repair = qa_repair_mode or (
            "auto" if is_easy_managed and qa_manifest is None else None
        )
        if effective_qa_repair == "auto" or qa_manifest:
            from dich_truyen_agent.orchestrator.final_qa import (
                run_batched_bilingual_qa,
                run_final_qa,
            )
            from dich_truyen_agent.orchestrator.routing_store import RoutingStore

            run_dir = Path(state["run_dir"])
            store = RoutingStore(run_dir)
            scope_digest = (
                sha256_file(paths.source_scope)
                if paths.source_scope.is_file()
                else (sha256_file(paths.chapters) if paths.chapters.is_file() else "")
            )

            # Run batched agy bilingual semantic QA + surgical line-patch on easy-v1 chapters
            ran_batched_bqa = False
            if (
                effective_qa_repair == "auto"
                and qa_manifest is None
                and is_easy_managed
                and runner is not None
                and hasattr(runner, "open_translation_session")
            ):
                from dich_truyen_agent.orchestrator.easy_prompt import (
                    is_runtime_author_note,
                )
                from dich_truyen_agent.qa import _find_archaic_modern_pronoun_hits

                esc_model = (
                    getattr(config, "escalation_model", None) or "gemini-4-neon-medium"
                )
                is_archaic_style = False
                if paths.style.is_file():
                    try:
                        st_y = yaml.safe_load(paths.style.read_text(encoding="utf-8"))
                        if isinstance(st_y, dict):
                            is_archaic_style = (
                                str(st_y.get("tone") or "").strip().lower() == "archaic"
                            )
                    except Exception:
                        is_archaic_style = False
                cat_for_qa = (
                    load_yaml_model(paths.chapters, ChapterCatalog)
                    if paths.chapters.is_file()
                    else None
                )
                prov_path = paths.reports / "easy-provenance.json"
                prov_map: dict[str, Any] = {}
                if prov_path.is_file():
                    try:
                        loaded_p = json.loads(prov_path.read_text(encoding="utf-8"))
                        if isinstance(loaded_p, dict):
                            prov_map = loaded_p
                    except Exception:
                        prov_map = {}

                from dich_truyen_agent.orchestrator.models import (
                    SUPPORTED_EASY_REVISIONS,
                )

                easy_cids: list[int] = []
                for ch in cat_for_qa.chapters if cat_for_qa else []:
                    rf = paths.raw / ch.raw_filename
                    tf = paths.translations / ch.translation_filename
                    if not rf.is_file() or not tf.is_file():
                        continue
                    has_archaic_pronoun_hit = False
                    if is_archaic_style:
                        try:
                            has_archaic_pronoun_hit = bool(
                                _find_archaic_modern_pronoun_hits(
                                    tf.read_text(encoding="utf-8")
                                )
                            )
                        except OSError:
                            has_archaic_pronoun_hit = False
                    if has_archaic_pronoun_hit:
                        easy_cids.append(ch.chapter_id)
                        continue
                    if prov_map:
                        entry = prov_map.get(str(ch.chapter_id))
                        if (
                            not isinstance(entry, dict)
                            or entry.get("revision") not in SUPPORTED_EASY_REVISIONS
                        ):
                            continue
                        if entry.get("is_note") is True:
                            continue
                        cur_sha = sha256_file(tf)
                        if entry.get("qa_audited_sha256") == cur_sha:
                            continue
                    else:
                        try:
                            if is_runtime_author_note(rf.read_text(encoding="utf-8")):
                                continue
                        except OSError:
                            pass
                    easy_cids.append(ch.chapter_id)
                if easy_cids:
                    ran_batched_bqa = True
                    _agy_qa_batch = make_agy_qa_batch_callable(
                        runner=runner,
                        workspace_root=workspace_root,
                        run_id=state["run_id"],
                        run_dir=run_dir,
                        quota_guard=active_quota_guard,
                        auto_wait_5h=bool(getattr(config, "quota_auto_wait_5h", True)),
                    )

                    bqa_res = run_batched_bilingual_qa(
                        workspace_root,
                        store=store,
                        scope_digest=scope_digest,
                        epoch=int(state.get("routing_epoch", 0)),
                        chapter_ids=easy_cids,
                        agy_batch_call=_agy_qa_batch,
                        model=esc_model,
                        tracer=tracer,
                        chapter_revisions={
                            cid: str(
                                (prov_map.get(str(cid)) or {}).get("revision")
                                or "easy-v2"
                            )
                            for cid in easy_cids
                        },
                    )
                    if bqa_res["status"] in ("paused", "quota_wait_5h"):
                        return {
                            "status": bqa_res["status"],
                            "error_code": bqa_res.get("error_code"),
                            "error_message": f"Batched bilingual QA paused ({bqa_res.get('error_code')})",
                        }
                    if bqa_res["status"] == "ok" and prov_map and cat_for_qa:
                        by_cid = {c.chapter_id: c for c in cat_for_qa.chapters}
                        audited_target = (
                            bqa_res["audited_chapters"]
                            if "audited_chapters" in bqa_res
                            else easy_cids
                        )
                        for audited_cid in audited_target:
                            ch_ent = by_cid.get(audited_cid)
                            if ch_ent:
                                tf_a = paths.translations / ch_ent.translation_filename
                                if tf_a.is_file() and str(audited_cid) in prov_map:
                                    prov_map[str(audited_cid)]["qa_audited_sha256"] = (
                                        sha256_file(tf_a)
                                    )
                        atomic_write_text(
                            prov_path, json.dumps(prov_map, indent=2, sort_keys=True)
                        )

            if qa_manifest is not None or not ran_batched_bqa:
                fqa_mode = (
                    "report"
                    if qa_manifest is None and is_easy_managed
                    else (effective_qa_repair or "report")
                )
                fqa_res = run_final_qa(
                    workspace_root,
                    {
                        "store": store,
                        "scope_digest": scope_digest,
                        "epoch": int(state.get("routing_epoch", 0)),
                        "scan_findings": lambda r: [
                            {
                                "chapter_id": f.chapter_id,
                                "severity": f.severity,
                                "reason_code": str(
                                    f.details.get("reason_code") or f.finding_type.value
                                ),
                            }
                            for f in run_qa_check(r).findings
                        ],
                    },
                    mode=fqa_mode,
                    manifest=Path(qa_manifest) if qa_manifest else None,
                )
                if fqa_res["status"] in ("paused", "quota_wait_5h", "blocked"):
                    return {
                        "status": fqa_res["status"],
                        "error_code": fqa_res.get("error_code") or "needs_repair",
                        "error_message": f"Final QA repair ended with {fqa_res['status']} ({fqa_res.get('error_code')})",
                    }
            report = run_qa_check(workspace_root)
            if scope_digest:
                from dich_truyen_agent.qa import merge_ledger_findings

                ledger_findings = store.list_findings(
                    scope_digest, include_resolved=False
                )
                if ledger_findings:
                    cat = (
                        load_yaml_model(paths.chapters, ChapterCatalog)
                        if paths.chapters.is_file()
                        else None
                    )
                    cur_hashes = (
                        {
                            ch.chapter_id: sha256_file(
                                paths.translations / ch.translation_filename
                            )
                            for ch in cat.chapters
                            if (paths.translations / ch.translation_filename).is_file()
                        }
                        if cat
                        else {}
                    )
                    report = merge_ledger_findings(report, ledger_findings, cur_hashes)
            atomic_write_yaml(qa_rep_path, report)

        error_count = report.summary.get("error_count", 0)
        if error_count > 0:
            return {
                "status": "blocked",
                "error_code": "needs_repair",
                "error_message": f"QA check found {error_count} critical errors. Review {qa_rep_path}",
            }

        report_hash = sha256_file(qa_rep_path)
        evidence_hashes = _compute_qa_evidence_hashes(workspace_root)
        return {
            "phase": "qa_decision",
            "approval_report_path": "reports/qa-report.yaml",
            "approval_report_hash": report_hash,
            "approval_evidence_hashes": evidence_hashes,
        }

    # 10. QA Decision Node (auto policy or interrupt)
    def qa_decision_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)
        qa_rep_path = paths.reports / "qa-report.yaml"
        if not qa_rep_path.is_file():
            return {
                "status": "blocked",
                "error_message": "QA report missing before approval decision",
            }
        report = load_yaml_model(qa_rep_path, QAReport)

        report_hash = state.get("approval_report_hash") or sha256_file(qa_rep_path)
        evidence_hashes = state.get(
            "approval_evidence_hashes"
        ) or _compute_qa_evidence_hashes(workspace_root)

        auto_approve = config.auto_approve if config else False
        findings_count = report.summary.get("findings_count", len(report.findings))

        # Auto-approve policy requires ZERO findings (errors or warnings)
        if auto_approve and findings_count == 0:
            return {
                "pending_approval": None,
                "approval_report_hash": report_hash,
                "approval_evidence_hashes": evidence_hashes,
                "phase": "approve_qa",
            }

        # Interrupt for manual decision (or when auto policy pauses due to findings)
        interrupt_val = {
            "type": "qa_approval",
            "report_path": "reports/qa-report.yaml",
            "report_hash": report_hash,
            "evidence_hashes": evidence_hashes,
            "error_count": report.summary.get("error_count", 0),
            "warning_count": report.summary.get("warning_count", 0),
            "findings_count": findings_count,
        }

        decision = interrupt(interrupt_val)

        # On resume: verify decision
        approved = False
        if isinstance(decision, bool):
            approved = decision
        elif isinstance(decision, dict):
            approved = bool(decision.get("approved"))
        elif isinstance(decision, str) and decision.lower() in {
            "approve",
            "approved",
            "yes",
        }:
            approved = True

        if not approved:
            return {"status": "blocked", "error_message": "QA approval rejected"}

        # Verify evidence has not changed while waiting for decision
        current_report_hash = (
            sha256_file(qa_rep_path) if qa_rep_path.is_file() else None
        )
        try:
            current_evidence_hashes = _compute_qa_evidence_hashes(workspace_root)
        except Exception as err:
            return {
                "status": "blocked",
                "pending_approval": None,
                "error_message": f"cannot approve QA: workspace evidence changed during pause ({err})",
            }
        if (
            current_report_hash != report_hash
            or current_evidence_hashes != evidence_hashes
        ):
            return {
                "status": "blocked",
                "pending_approval": None,
                "error_message": "cannot approve QA: workspace evidence changed during pause",
            }

        return {
            "pending_approval": None,
            "approval_report_hash": report_hash,
            "approval_evidence_hashes": evidence_hashes,
            "phase": "approve_qa",
        }

    # 11. Approve QA Node
    def approve_qa_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)
        qa_rep_path = paths.reports / "qa-report.yaml"
        report = (
            load_yaml_model(qa_rep_path, QAReport) if qa_rep_path.is_file() else None
        )

        app_res = approve_current_qa(workspace_root, report=report, allow_warnings=True)
        if app_res.status is not OperationStatus.OK:
            return {
                "status": "blocked",
                "error_message": f"QA approval failed: {app_res.reason}",
            }

        gate_res = check_orchestrator_gate(workspace_root, CheckpointType.QA_APPROVED)
        if gate_res.status is not OperationStatus.OK:
            return {
                "status": "blocked",
                "error_message": f"QA gate check failed after approval: {gate_res.reason}",
            }

        if state["stop_after"] == "qa":
            return {"status": "completed", "phase": "qa"}
        return {"phase": "export"}

    # 12. Export Node
    def export_node(state: BookOrchestratorState) -> dict[str, Any]:
        workspace_root = Path(state["workspace_root"])
        paths = workspace_paths(workspace_root.parent, workspace_root.name)

        # 1. Recheck QA gate immediately before export
        gate_res = check_orchestrator_gate(workspace_root, CheckpointType.QA_APPROVED)
        if gate_res.status is not OperationStatus.OK:
            return {
                "status": "blocked",
                "error_message": f"Export blocked: QA gate is not approved ({gate_res.reason})",
            }

        # 2. Get requested formats
        formats = config.formats if config and config.formats else ["epub", "azw3"]

        # 3. Run export_book
        export_res = export_book(workspace_root, formats=formats)
        if export_res.status is not OperationStatus.OK:
            return {
                "status": "blocked",
                "error_message": f"export failed: {export_res.reason}",
            }

        # 4. Verify every explicitly requested format exists and has size > 0
        try:
            metadata = load_yaml_model(paths.book, BookMetadata)
            slug = metadata.book_slug
        except Exception as e:
            return {
                "status": "blocked",
                "error_message": f"failed to load book metadata for export verification: {e}",
            }

        missing_formats = []
        for fmt in formats:
            fmt_clean = fmt.lower().strip()
            export_file = paths.exports / f"{slug}.{fmt_clean}"
            if not export_file.is_file() or export_file.stat().st_size == 0:
                missing_formats.append(fmt_clean)

        if missing_formats:
            return {
                "status": "blocked",
                "error_message": (
                    f"export output file missing or empty for requested format(s): {', '.join(missing_formats)}. "
                    f"Export detail: {export_res.reason}"
                ),
            }

        return {"status": "completed", "phase": "export"}

    # 13. Done Node
    def done_node(state: BookOrchestratorState) -> dict[str, Any]:
        return {"status": "completed"}

    # 14. Blocked Node
    def blocked_node(state: BookOrchestratorState) -> dict[str, Any]:
        return {"status": "blocked"}

    # Router logic
    def route_inspect(state: BookOrchestratorState) -> str:
        if state.get("status") == "completed":
            return "done_node"
        if state.get("status") == "blocked":
            return "blocked_node"
        ph = state.get("phase", "crawl")
        if ph == "crawl":
            return "crawl_node"
        if ph == "translate":
            return "metadata_node"
        if ph == "qa":
            return "qa_node"
        if ph == "export":
            return "export_node"
        return "blocked_node"

    def route_crawl(state: BookOrchestratorState) -> str:
        if state.get("status") == "blocked":
            return "blocked_node"
        ph = state.get("phase")
        if ph == "profile_repair":
            return "profile_repair_node"
        if ph == "crawl_report":
            return "crawl_report_node"
        return "blocked_node"

    def route_profile_repair(state: BookOrchestratorState) -> str:
        if state.get("status") in ("paused", "quota_wait_5h"):
            return END
        if state.get("status") == "blocked":
            return "blocked_node"
        ph = state.get("phase")
        if ph == "crawl":
            return "crawl_node"
        if ph == "profile_repair":
            return "profile_repair_node"
        return "blocked_node"

    def route_crawl_report(state: BookOrchestratorState) -> str:
        if state.get("status") == "blocked":
            return "blocked_node"
        ph = state.get("phase")
        if ph == "profile_repair":
            return "profile_repair_node"
        if ph == "crawl_decision":
            return "crawl_decision_node"
        return "blocked_node"

    def route_crawl_decision(state: BookOrchestratorState) -> str:
        if state.get("status") == "blocked":
            return "blocked_node"
        ph = state.get("phase")
        if ph == "crawl_report":
            return "crawl_report_node"
        if ph == "approve_crawl":
            return "approve_crawl_node"
        return "blocked_node"

    def route_approve_crawl(state: BookOrchestratorState) -> str:
        if state.get("status") == "completed":
            return "done_node"
        if state.get("status") == "blocked":
            return "blocked_node"
        return "metadata_node"

    def route_metadata(state: BookOrchestratorState) -> str:
        if state.get("status") in ("paused", "quota_wait_5h"):
            return END
        if state.get("status") == "completed":
            return "done_node"
        if state.get("status") == "blocked":
            return "blocked_node"
        return "translate_node"

    def route_translate(state: BookOrchestratorState) -> str:
        if state.get("status") in ("paused", "quota_wait_5h"):
            return END
        if state.get("status") == "completed":
            return "done_node"
        if state.get("status") == "blocked":
            return "blocked_node"
        if state.get("phase") == "translate":
            return "translate_node"
        return "qa_node"

    def route_qa(state: BookOrchestratorState) -> str:
        if state.get("status") in ("paused", "quota_wait_5h"):
            return END
        if state.get("status") == "completed":
            return "done_node"
        if state.get("status") == "blocked":
            return "blocked_node"
        ph = state.get("phase")
        if ph == "qa_decision":
            return "qa_decision_node"
        if ph == "export":
            return "export_node"
        return "blocked_node"

    def route_qa_decision(state: BookOrchestratorState) -> str:
        if state.get("status") == "blocked":
            return "blocked_node"
        ph = state.get("phase")
        if ph == "approve_qa":
            return "approve_qa_node"
        return "blocked_node"

    def route_approve_qa(state: BookOrchestratorState) -> str:
        if state.get("status") == "completed":
            return "done_node"
        if state.get("status") == "blocked":
            return "blocked_node"
        return "export_node"

    def route_export(state: BookOrchestratorState) -> str:
        if state.get("status") == "completed":
            return "done_node"
        return "blocked_node"

    # Assemble Graph
    builder = StateGraph(BookOrchestratorState)

    builder.add_node("inspect_node", inspect_node)
    builder.add_node("crawl_node", crawl_node)
    builder.add_node("profile_repair_node", profile_repair_node)
    builder.add_node("crawl_report_node", crawl_report_node)
    builder.add_node("crawl_decision_node", crawl_decision_node)
    builder.add_node("approve_crawl_node", approve_crawl_node)
    builder.add_node("metadata_node", metadata_node)
    builder.add_node("translate_node", translate_node)
    builder.add_node("qa_node", qa_node)
    builder.add_node("qa_decision_node", qa_decision_node)
    builder.add_node("approve_qa_node", approve_qa_node)
    builder.add_node("export_node", export_node)
    builder.add_node("done_node", done_node)
    builder.add_node("blocked_node", blocked_node)

    builder.add_edge(START, "inspect_node")
    builder.add_conditional_edges("inspect_node", route_inspect)
    builder.add_conditional_edges("crawl_node", route_crawl)
    builder.add_conditional_edges("profile_repair_node", route_profile_repair)
    builder.add_conditional_edges("crawl_report_node", route_crawl_report)
    builder.add_conditional_edges("crawl_decision_node", route_crawl_decision)
    builder.add_conditional_edges("approve_crawl_node", route_approve_crawl)
    builder.add_conditional_edges("metadata_node", route_metadata)
    builder.add_conditional_edges("translate_node", route_translate)
    builder.add_conditional_edges("qa_node", route_qa)
    builder.add_conditional_edges("qa_decision_node", route_qa_decision)
    builder.add_conditional_edges("approve_qa_node", route_approve_qa)
    builder.add_conditional_edges("export_node", route_export)
    builder.add_edge("done_node", END)
    builder.add_edge("blocked_node", END)

    active_checkpointer = checkpointer if checkpointer is not None else MemorySaver()
    return builder.compile(checkpointer=active_checkpointer)


class GraphRunner:
    """Convenience runner wrapping compiled graph invocation, interruption detection, and RunOutcome."""

    def __init__(
        self,
        ops: WorkspaceOps,
        runner: HarnessRunner,
        config: OrchestratorConfig,
        checkpointer: Any = None,
        journal: AttemptJournal | None = None,
        tracer: ActivityTracer | None = None,
        quota_guard: UltraQuotaGuard | None = None,
        hybrid_observer: Callable[..., None] | None = None,
        hybrid_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.ops = ops
        self.runner = runner
        self.config = config
        self.checkpointer = checkpointer or MemorySaver()
        self.quota_guard = quota_guard
        run_dir = config.workspace_root / "reports" / "runs" / config.run_id
        self.journal = journal or AttemptJournal(run_dir / "attempts.json")
        if tracer is not None:
            self.tracer = tracer
        else:
            loaded_summary: RunSummary | None = None
            summary_file = run_dir / "run_summary.json"
            if summary_file.is_file():
                try:
                    candidate = RunSummary.model_validate_json(
                        summary_file.read_text(encoding="utf-8")
                    )
                    if candidate.run_id == config.run_id:
                        loaded_summary = candidate
                except Exception:
                    loaded_summary = None
            self.tracer = ActivityTracer(
                run_dir,
                loaded_summary
                or RunSummary(
                    run_id=config.run_id,
                    status="running",
                    start_at=config.start_at,
                    stop_after=config.stop_after,
                    selected_span=(config.start_at, config.stop_after),
                    current_phase="inspect",
                    requested_formats=config.formats,
                    global_model=config.global_model,
                    translation_model=config.translation_model,
                    allow_harness_permission_bypass=config.allow_harness_permission_bypass,
                    run_policy=RunPolicy.from_config(config).model_dump(),
                ),
            )
        self.graph = build_orchestrator_graph(
            self.ops,
            self.runner,
            self.tracer,
            checkpointer=self.checkpointer,
            journal=self.journal,
            config=self.config,
            quota_guard=self.quota_guard,
            hybrid_observer=hybrid_observer,
            hybrid_factory=hybrid_factory,
        )

    def run(self, resume_decision: Any = None) -> RunOutcome:
        run_dir = self.config.workspace_root / "reports" / "runs" / self.config.run_id
        total_chapters = 0
        chapters_path = self.config.workspace_root / "chapters.yaml"
        if chapters_path.is_file():
            try:
                total_chapters = len(
                    load_yaml_model(chapters_path, ChapterCatalog).chapters
                )
            except Exception:
                total_chapters = 0

        thread_config = {
            "configurable": {"thread_id": self.config.run_id},
            "recursion_limit": max(2000, total_chapters * 2 + 100),
        }

        state_snapshot = self.graph.get_state(thread_config)
        is_paused = bool(
            state_snapshot.tasks and any(t.interrupts for t in state_snapshot.tasks)
        )

        if is_paused and resume_decision is None:
            interrupt_val = state_snapshot.tasks[0].interrupts[0].value
            pending_app = (
                interrupt_val.get("type")
                if isinstance(interrupt_val, dict)
                else "approval"
            )
            rep_path = (
                interrupt_val.get("report_path")
                if isinstance(interrupt_val, dict)
                else None
            )
            rep_hash = (
                interrupt_val.get("report_hash")
                if isinstance(interrupt_val, dict)
                else None
            )
            self.tracer.update_status(
                "paused",
                pending_approval=pending_app,
                approval_report_path=rep_path,
            )
            return RunOutcome(
                status="paused",
                run_id=self.config.run_id,
                selected_span=(self.config.start_at, self.config.stop_after),
                current_phase=state_snapshot.values.get(
                    "phase",
                    "qa_decision" if pending_app == "qa_approval" else "crawl_decision",
                ),
                pending_approval=pending_app,
                approval_report_path=rep_path,
                approval_report_hash=rep_hash,
                exit_code=2,
                next_command=f"orchestrate --workspace {self.config.workspace_root} --resume --decision approve",
                data={"interrupt": interrupt_val},
            )

        if (
            not is_paused
            and resume_decision is None
            and not state_snapshot.next
            and state_snapshot.values
            and state_snapshot.values.get("status") not in ("paused", "quota_wait_5h")
        ):
            raw_output = dict(state_snapshot.values)
            final_status = raw_output.get("status", "completed")
            if final_status == "completed":
                exit_code = 0
            elif final_status == "blocked":
                exit_code = 3
            else:
                exit_code = 1
            return RunOutcome(
                status=final_status,
                run_id=self.config.run_id,
                selected_span=(self.config.start_at, self.config.stop_after),
                current_phase=raw_output.get("phase", self.config.stop_after),
                error_message=raw_output.get("error_message"),
                error_code=raw_output.get("error_code"),
                exit_code=exit_code,
                data={
                    k: raw_output[k]
                    for k in ("quota_reset_at", "quota_pause_reason")
                    if raw_output.get(k) is not None
                },
            )

        self.tracer.update_status("running", clear_transient=True)

        if resume_decision is not None:
            from langgraph.types import Command

            raw_output = self.graph.invoke(
                Command(resume=resume_decision),
                config=thread_config,
                durability="sync",
            )
        elif state_snapshot.next:
            raw_output = self.graph.invoke(
                None,
                config=thread_config,
                durability="sync",
            )
        elif state_snapshot.values and state_snapshot.values.get("status") in (
            "paused",
            "quota_wait_5h",
        ):
            raw_output = self.graph.invoke(
                {
                    "status": "running",
                    "pending_approval": None,
                    "error_code": None,
                    "error_message": None,
                    "quota_reset_at": None,
                    "quota_pause_reason": None,
                },
                config=thread_config,
                durability="sync",
            )
        else:
            from dich_truyen_agent.orchestrator.state import create_initial_state

            initial_state = create_initial_state(self.config, run_dir)
            raw_output = self.graph.invoke(
                initial_state,
                config=thread_config,
                durability="sync",
            )

        # Check if graph paused on interrupt
        state_snapshot = self.graph.get_state(thread_config)
        is_paused = bool(
            state_snapshot.tasks and any(t.interrupts for t in state_snapshot.tasks)
        )

        if is_paused:
            interrupt_val = state_snapshot.tasks[0].interrupts[0].value
            pending_app = (
                interrupt_val.get("type")
                if isinstance(interrupt_val, dict)
                else "approval"
            )
            rep_path = (
                interrupt_val.get("report_path")
                if isinstance(interrupt_val, dict)
                else None
            )
            rep_hash = (
                interrupt_val.get("report_hash")
                if isinstance(interrupt_val, dict)
                else None
            )
            self.tracer.update_status(
                "paused",
                pending_approval=pending_app,
                approval_report_path=rep_path,
            )
            return RunOutcome(
                status="paused",
                run_id=self.config.run_id,
                selected_span=(self.config.start_at, self.config.stop_after),
                current_phase=raw_output.get(
                    "phase",
                    "qa_decision" if pending_app == "qa_approval" else "crawl_decision",
                ),
                pending_approval=pending_app,
                approval_report_path=rep_path,
                approval_report_hash=rep_hash,
                exit_code=2,
                next_command="orchestrate --resume --decision approve",
                data={"interrupt": interrupt_val},
            )

        final_status = raw_output.get("status", "completed")
        if final_status == "completed":
            exit_code = 0
        elif final_status in ("paused", "quota_wait_5h"):
            exit_code = 2
        elif final_status == "blocked":
            exit_code = 3
        else:
            exit_code = 1

        err_msg = raw_output.get("error_message")
        self.tracer.update_status(
            final_status,
            current_phase=raw_output.get("phase"),
            error_code=raw_output.get("error_code"),
            error_message=err_msg,
            clear_transient=(final_status == "completed"),
        )

        next_cmd = (
            f"orchestrate --workspace {self.config.workspace_root} --resume"
            if final_status in ("paused", "quota_wait_5h")
            else None
        )
        outcome_data: dict[str, Any] = {}
        if raw_output.get("quota_reset_at") is not None:
            outcome_data["quota_reset_at"] = raw_output.get("quota_reset_at")
        if raw_output.get("quota_pause_reason") is not None:
            outcome_data["quota_pause_reason"] = raw_output.get("quota_pause_reason")

        return RunOutcome(
            status=final_status,
            run_id=self.config.run_id,
            selected_span=(self.config.start_at, self.config.stop_after),
            current_phase=raw_output.get("phase", self.config.stop_after),
            error_message=err_msg,
            error_code=raw_output.get("error_code"),
            exit_code=exit_code,
            next_command=next_cmd,
            data=outcome_data,
        )
