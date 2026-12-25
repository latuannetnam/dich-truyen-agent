from __future__ import annotations

from pathlib import Path
import random
import re
from typing import Any

from dich_truyen_agent.glossary import _to_glossary_context_term
from dich_truyen_agent.models import (
    BookGlossary,
    GlossaryContext,
    GlossaryContextTerm,
    GlossaryTerm,
)
from dich_truyen_agent.orchestrator.runners.llama_server import (
    STATIC_SYSTEM_GLOSSARY_MAX_CHARS,
    _format_style_block,
)
from dich_truyen_agent.storage import load_yaml_model

_IY_FOLD_MAP = str.maketrans(
    {
        "y": "i",
        "ý": "í",
        "ỳ": "ì",
        "ỷ": "ỉ",
        "ỹ": "ĩ",
        "ỵ": "ị",
        "Y": "I",
        "Ý": "Í",
        "Ỳ": "Ì",
        "Ỷ": "Ỉ",
        "Ỹ": "Ĩ",
        "Ỵ": "Ị",
    }
)


def fold_vi_lookup(text: str) -> str:
    """Fold Vietnamese case and i/y variants for glossary presence checks."""
    return text.lower().translate(_IY_FOLD_MAP)


def load_frozen_snapshot_glossary(
    snapshot_path: Path,
) -> tuple[BookGlossary, dict[str, list[str]]]:
    """Load a frozen BookGlossary snapshot YAML.

    BookGlossary/GlossaryTerm forbids extra fields and does not store
    rejected_aliases inline (those are derived separately from
    glossary_conflicts.yaml), so the returned alias map is empty.
    """
    glossary = load_yaml_model(snapshot_path, BookGlossary)
    return glossary, {}


def slice_sft_glossary(
    *,
    chapter_id: int,
    raw_text: str,
    vi_text: str,
    glossary_terms: dict[str, GlossaryTerm],
    rejected_aliases: dict[str, list[str]] | None = None,
) -> GlossaryContext:
    """Filter book glossary to terms present in raw_text AND matched in vi_text."""
    vi_folded = fold_vi_lookup(vi_text)
    aliases_map = rejected_aliases or {}
    relevant: dict[str, GlossaryContextTerm] = {}
    for term, entry in glossary_terms.items():
        if not term or term not in raw_text:
            continue
        target_folded = fold_vi_lookup(entry.translation)
        if not target_folded or target_folded not in vi_folded:
            continue
        filtered_aliases = [
            a
            for a in aliases_map.get(term, [])
            if fold_vi_lookup(a.strip()) != target_folded
        ]
        relevant[term] = _to_glossary_context_term(entry, filtered_aliases)
    return GlossaryContext(chapter_id=chapter_id, terms=relevant)


def apply_leaf_glossary_dropout(
    ctx: GlossaryContext,
    raw_text: str,
    *,
    dropout_rate: float = 0.15,
    max_occurrences: int = 5,
    rng: random.Random,
) -> tuple[GlossaryContext, list[str]]:
    """Randomly drop leaf/minor terms while protecting core/constrained glossary entries."""
    if dropout_rate <= 0.0 or not ctx.terms:
        return ctx, []
    kept: dict[str, GlossaryContextTerm] = {}
    dropped: list[str] = []
    for term, entry in ctx.terms.items():
        is_constrained = (
            bool(entry.rejected_aliases)
            or bool(entry.narrator_pronoun)
            or bool(entry.dialogue_pronouns)
        )
        occurrences = raw_text.count(term)
        eligible = (not is_constrained) and (occurrences <= max_occurrences)
        if eligible and rng.random() < dropout_rate:
            dropped.append(term)
        else:
            kept[term] = entry
    return GlossaryContext(chapter_id=ctx.chapter_id, terms=kept), dropped


def build_v2112_translate_messages(
    *,
    chapter_id: int,
    style_data: dict[str, Any],
    glossary_context_text: str,
    prev_tail_text: str,
    raw_text: str,
    is_continuation: bool = False,
    system_glossary_context_text: str | None = None,
) -> list[dict[str, str]]:
    """Build exact v2.11.2 system+user messages matching LlamaServerRunner.translate_text."""
    style_block = _format_style_block(style_data)
    static_candidate = (
        system_glossary_context_text
        if system_glossary_context_text is not None
        else glossary_context_text
    ).strip()
    use_static = (
        bool(static_candidate)
        and len(static_candidate) <= STATIC_SYSTEM_GLOSSARY_MAX_CHARS
    )
    system_parts = [
        "Bạn là dịch giả văn học Trung-Việt chuyên nghiệp.",
        style_block,
        (
            "YÊU CẦU ĐỊNH DẠNG:\n"
            "1. CHỈ xuất văn bản dịch tiếng Việt thuần túy; KHÔNG xuất YAML, KHÔNG ghi chú, KHÔNG sót chữ Hán.\n"
            "2. Dùng đúng mọi thuật ngữ trong bảng Glossary Context và cấm dùng `rejected_aliases`.\n"
            "3. Tuân thủ đúng chỉ thị tiêu đề của từng đoạn ở phần người dùng.\n"
            "4. Dịch ĐẦY ĐỦ từng đoạn, không tóm tắt hay bỏ sót câu; giữ nguyên các dòng phân cảnh (ví dụ `————`)."
        ),
    ]
    if use_static:
        system_parts.append(f"### Glossary Context\n{static_candidate}")
    system_prompt = "\n\n".join(system_parts)

    if is_continuation:
        header_rule = (
            "PHẦN TIẾP NỐI của chương: KHÔNG lặp lại tiêu đề chương "
            "`# Chương ...`, tiếp nối mạch văn và xưng hô từ `prev_tail`."
        )
    else:
        header_rule = (
            f"Chunk đầu: dòng 1 bắt buộc là `# Chương {chapter_id}: <Tiêu đề Hán-Việt>` "
            "đầy đủ dấu tiếng Việt; dòng 2 để trống; nội dung từ dòng 3."
        )
    user_parts = [
        f"### chapter_id: {chapter_id}",
        f"### Yêu cầu đoạn\n{header_rule}",
    ]
    if not use_static and glossary_context_text.strip():
        user_parts.append(f"### Glossary Context\n{glossary_context_text.strip()}")
    if prev_tail_text.strip():
        user_parts.append(
            f"### Ngữ cảnh liền trước (prev_tail)\n{prev_tail_text.strip()}"
        )
    user_parts.append(f"### Nguyên tác tiếng Trung\n{raw_text.strip()}")
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def build_v2112_repair_messages(
    *,
    chapter_id: int,
    style_data: dict[str, Any],
    glossary_context_text: str,
    bad_lines: list[dict[str, Any]],
    missing_terms: list[dict[str, str]] | None = None,
    translated_lines: list[str] | None = None,
    raw_text: str | None = None,
) -> list[dict[str, str]]:
    """Build exact v2.11.2 system+user messages matching LlamaServerRunner.repair_lines."""
    allowed = {
        int(item["line"])
        for item in bad_lines
        if isinstance(item.get("line"), int) and not isinstance(item.get("line"), bool)
    }
    candidate_line_nos: list[int] = []
    if missing_terms and translated_lines:
        body_indices = [
            idx + 1
            for idx, line in enumerate(translated_lines)
            if line.strip() and not (idx == 0 and line.lstrip().startswith("#"))
        ]
        if not body_indices:
            body_indices = [
                idx + 1 for idx, line in enumerate(translated_lines) if line.strip()
            ]
        selected: set[int] = set()
        if raw_text and body_indices:
            raw_paras = [p for p in re.split(r"\n+", raw_text) if p.strip()]
            for miss in missing_terms:
                term = str(miss.get("term") or "")
                if not term:
                    continue
                p_idx = next((i for i, p in enumerate(raw_paras) if term in p), None)
                if len(raw_paras) > 1 and p_idx is not None:
                    ratio = p_idx / (len(raw_paras) - 1)
                else:
                    pos = raw_text.find(term)
                    ratio = pos / max(1, len(raw_text) - 1) if pos >= 0 else -1.0
                if ratio < 0:
                    selected.update(body_indices)
                else:
                    center = round(ratio * (len(body_indices) - 1))
                    lo = max(0, center - 2)
                    hi = min(len(body_indices), center + 3)
                    selected.update(body_indices[lo:hi])
        else:
            selected.update(body_indices)
        candidate_line_nos = sorted(ln for ln in selected if ln not in allowed)

    system_prompt = (
        "Bạn là biên tập viên sửa lỗi bản dịch Trung-Việt. "
        f"Profile: {style_data.get('name', 'general')} (tone: {style_data.get('tone', '')}). "
        "CHỈ xuất DUY NHẤT JSON đúng schema: "
        '{"patches": [{"line": <int>, "text": "<dòng đã sửa, không chứa xuống dòng>"}]}.'
    )
    user_lines = [
        f"chapter_id: {chapter_id}",
        f"Glossary:\n{glossary_context_text.strip()}"
        if glossary_context_text.strip()
        else "",
    ]
    if bad_lines:
        user_lines.append("Các dòng cần sửa:")
        for item in bad_lines:
            user_lines.append(
                f"- Dòng {item['line']} (lỗi: {item.get('reason', '')})\n"
                f"  Trước: {item.get('before', '')}\n"
                f"  Lỗi: {item.get('text', '')}\n"
                f"  Sau: {item.get('after', '')}"
            )
    if missing_terms:
        user_lines.append("Thuật ngữ glossary còn thiếu cần bổ sung/sửa đúng bản dịch:")
        for miss in missing_terms:
            term = miss.get("term", "")
            expected = miss.get("expected", "")
            snippet = str(miss.get("snippet") or "").strip()
            if snippet:
                user_lines.append(f"- {term} => {expected} (ngữ cảnh gốc: {snippet})")
            else:
                user_lines.append(f"- {term} => {expected}")
        if candidate_line_nos and translated_lines:
            user_lines.append(
                "Các dòng ứng viên có thể sửa (chọn đúng dòng tương ứng ngữ cảnh gốc):"
            )
            for ln in candidate_line_nos:
                user_lines.append(f"- Dòng {ln}: {translated_lines[ln - 1]}")
    user_content = "\n".join(part for part in user_lines if part)
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
