"""H1-H3 prompt builders, glossary filtering, and delimiter safety for Hy-MT3."""

from __future__ import annotations

from typing import Any

from dich_truyen_agent.orchestrator.easy_prompt import (
    DEFAULT_SOFT_GLOSSARY_CAP,
    _format_glossary_line,
    _select_easy_glossary,
    describe_author_note_fidelity_issues,
)

SOURCE_DELIM = "【待翻译文本】"
TAIL_DELIM = "【背景信息，仅供参考，禁止复述】"
NOTE_REPAIR_MARKER = "YÊU CẦU SỬA LỖI BẮT BUỘC"
_ALL_DELIMS = (SOURCE_DELIM, TAIL_DELIM)


def _select_unambiguous_delimiters(source: str, tail: str) -> tuple[str, str]:
    """Return delimiters guaranteed not to collide with source or tail (never mutates text)."""
    combined = f"{source}\n{tail}"
    src_d = SOURCE_DELIM
    tail_d = TAIL_DELIM
    if src_d not in combined and tail_d not in combined:
        return src_d, tail_d
    # Pick unambiguous numbered bracket fences without altering any source character.
    for tag in range(1, 100):
        cand_src = f"<<<待翻译文本#{tag}>>>"
        cand_tail = f"<<<背景信息#{tag}>>>"
        if cand_src not in combined and cand_tail not in combined:
            return cand_src, cand_tail
    raise ValueError("cannot choose unambiguous prompt delimiters")


def render(
    mode: str,
    source: str,
    terms: tuple[str, ...] | list[str],
    style: str,
    tail: str,
    *,
    note: bool = False,
    previous_note: bool = False,
    disambiguate_delimiters: bool = True,
) -> list[dict[str, str]]:
    """Render a single user message for Hy-MT3 modes H1, H2, or H3."""
    if mode not in {"H1", "H2", "H3"}:
        raise ValueError("unknown prompt")
    if not disambiguate_delimiters:
        if any(d in source or d in tail for d in _ALL_DELIMS):
            raise ValueError("delimiter collision in source or tail")
        src_delim, tail_delim = SOURCE_DELIM, TAIL_DELIM
    else:
        src_delim, tail_delim = _select_unambiguous_delimiters(source, tail or "")

    parts = ["请将待翻译文本翻译为越南语，只输出译文，不要额外解释。"]
    if mode != "H1":
        parts += [
            "参考下面的翻译：",
            *terms,
            "风格和称谓要求：" + style,
            "保留标题、段落、数字、对话和括号内的内容。",
        ]
    if mode == "H3" and tail and not (note or previous_note):
        parts += [tail_delim, tail]
    parts += [src_delim, source]
    return [{"role": "user", "content": "\n".join(parts)}]


def select_t_terms(
    raw_span: str,
    glossary: dict[str, Any],
    *,
    soft_cap: int = DEFAULT_SOFT_GLOSSARY_CAP,
) -> tuple[list[str], list[str], dict[str, int]]:
    """Filter glossary terms to those present in raw_span via easy_prompt helpers."""
    required, kept_opt, _notes, dropped = _select_easy_glossary(
        raw_span, glossary, soft_cap
    )
    return required, kept_opt, dropped


def glossary_context_to_dict(chapter_ctx: Any) -> dict[str, Any]:
    """Convert a GlossaryContext (or plain dict) into the dict shape expected by easy_prompt."""
    if isinstance(chapter_ctx, dict):
        return dict(chapter_ctx)
    terms = getattr(chapter_ctx, "terms", None) or {}
    out: dict[str, Any] = {}
    for src, entry in terms.items():
        if hasattr(entry, "model_dump"):
            out[src] = entry.model_dump(mode="json")
        else:
            out[src] = entry
    return out


def format_term_line(src: str, entry: Any) -> tuple[str, bool]:
    """Expose easy_prompt._format_glossary_line required status for tests and callers."""
    line, is_req, _cat, _note = _format_glossary_line(src, entry)
    return line, is_req


def _style_summary(style: str | dict[str, Any]) -> str:
    if isinstance(style, str):
        return style
    name = str(style.get("name") or "general")
    tone = str(style.get("tone") or "")
    return f"{name} ({tone})" if tone else name


def build_t_prompt(
    mode: str,
    raw_span: str,
    chapter_ctx: Any,
    style: str | dict[str, Any],
    tail: str,
    *,
    note: bool = False,
    previous_note: bool = False,
    continuation: bool = False,
    prev_chunk_vi: str = "",
    soft_cap: int = DEFAULT_SOFT_GLOSSARY_CAP,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Build a Hy-MT3 single-user-message prompt and return selection metadata."""
    gloss = glossary_context_to_dict(chapter_ctx)
    required, optional, dropped = select_t_terms(raw_span, gloss, soft_cap=soft_cap)
    effective_tail = ""
    if mode == "H3" and not (note or previous_note):
        effective_tail = prev_chunk_vi if continuation else (tail or "")
    terms = tuple(required + optional)
    messages = render(
        mode,
        raw_span,
        terms,
        _style_summary(style),
        effective_tail,
        note=note,
        previous_note=previous_note,
    )
    meta = {
        "mode": mode,
        "required_terms": required,
        "optional_terms": optional,
        "dropped": dropped,
        "used_tail": bool(effective_tail),
        "continuation": bool(continuation),
        "note": bool(note),
        "previous_note": bool(previous_note),
    }
    return messages, meta


def render_note_repair(
    raw_note: str,
    guidance: str,
    terms: tuple[str, ...] | list[str],
    style: str | dict[str, Any],
) -> list[dict[str, str]]:
    """Keep author-note repair instruction separate from source data (preserves echo guard)."""
    src_delim, _ = _select_unambiguous_delimiters(raw_note, guidance)
    parts = [
        "请将待翻译文本翻译为越南语，只输出译文，不要额外解释。",
        f"[{NOTE_REPAIR_MARKER}]: {guidance}",
    ]
    if terms:
        parts += ["参考下面的翻译：", *terms]
    parts += [
        "风格和称谓要求：" + _style_summary(style),
        src_delim,
        raw_note,
    ]
    return [{"role": "user", "content": "\n".join(parts)}]


def check_note_echo_and_fidelity(
    raw_note: str, vi_text: str, *, chapter_id: int
) -> tuple[list[str], str]:
    """Validate author-note fidelity and reject leaked repair markers."""
    errors, guidance = describe_author_note_fidelity_issues(
        raw_note, vi_text, chapter_id=chapter_id
    )
    if NOTE_REPAIR_MARKER in (vi_text or ""):
        errors = [*errors, "repair_instruction_echo"]
    return errors, guidance
