from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

import yaml

from dich_truyen_agent.models import GlossaryTerm
from dich_truyen_agent.text_norm import CJK_IDEOGRAPH_RE

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_UNCLOSED_RE = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(
    r"^```(?:ya?ml)?\s*\r?\n?(.*?)\r?\n?```$", re.DOTALL | re.IGNORECASE
)

TRANSLATION_DELIM = "===TRANSLATION==="
GLOSSARY_DELIM = "===GLOSSARY_YAML==="


@dataclass
class ParsedGeneralOutput:
    """Parsed result from a `general_novel` completion."""

    translation_text: str
    proposals: dict[str, GlossaryTerm] = field(default_factory=dict)
    raw_glossary_yaml: str = ""
    thinking_leaked: bool = False
    format_delimiter_missing: bool = False
    glossary_yaml_invalid: bool = False


def strip_thinking_blocks(text: str) -> tuple[str, bool]:
    """Remove `<think>...</think>` blocks and return (cleaned_text, thinking_leaked)."""
    leaked = False
    cleaned = text
    if _THINK_BLOCK_RE.search(cleaned):
        cleaned = _THINK_BLOCK_RE.sub("", cleaned)
        leaked = True
    if _THINK_UNCLOSED_RE.search(cleaned):
        cleaned = _THINK_UNCLOSED_RE.sub("", cleaned)
        leaked = True
    return cleaned.strip(), leaked


def _cjk_count(text: str) -> int:
    return len(CJK_IDEOGRAPH_RE.findall(text))


def split_cjk_chunks(text: str, *, max_cjk: int = 2500) -> list[str]:
    """Split text at paragraph boundaries so each chunk stays within `max_cjk` Hanzi."""
    stripped = text.strip()
    if not stripped:
        return []
    if _cjk_count(stripped) <= max_cjk:
        return [stripped]

    paragraphs = stripped.split("\n\n")
    chunks: list[str] = []
    current: list[str] = []
    current_cjk = 0

    for para in paragraphs:
        para_cjk = _cjk_count(para)
        if current and current_cjk + para_cjk > max_cjk:
            chunks.append("\n\n".join(current))
            current = []
            current_cjk = 0
        if para_cjk > max_cjk and "\n" in para:
            sublines = para.split("\n")
            sub_buf: list[str] = []
            sub_cjk = 0
            for line in sublines:
                line_cjk = _cjk_count(line)
                if sub_buf and sub_cjk + line_cjk > max_cjk:
                    chunks.append("\n".join(sub_buf))
                    sub_buf = []
                    sub_cjk = 0
                sub_buf.append(line)
                sub_cjk += line_cjk
            if sub_buf:
                current.append("\n".join(sub_buf))
                current_cjk += sub_cjk
        else:
            current.append(para)
            current_cjk += para_cjk

    if current:
        chunks.append("\n\n".join(current))
    return chunks


def _format_style_block(style_data: dict[str, Any]) -> str:
    sections: list[str] = []
    name = style_data.get("name", "general")
    desc = style_data.get("description", "")
    sections.append(f"Profile: {name}\n{desc}".strip())

    for key, title in (
        ("guidelines", "Quy tắc dịch & đại từ"),
        ("emotion_guidelines", "Cảm xúc"),
        ("voice_guidelines", "Khẩu khí đối thoại"),
        ("rhythm_guidelines", "Nhịp điệu câu văn"),
    ):
        items = style_data.get(key)
        if isinstance(items, list) and items:
            bullets = "\n".join(f"- {item}" for item in items)
            sections.append(f"{title}:\n{bullets}")

    vocab = style_data.get("vocabulary")
    if isinstance(vocab, dict) and vocab:
        pairs = "\n".join(f"- {src} => {tgt}" for src, tgt in vocab.items())
        sections.append(f"Từ vựng cố định:\n{pairs}")

    examples = style_data.get("examples")
    if isinstance(examples, list) and examples:
        rendered = []
        for ex in examples[:4]:
            if isinstance(ex, dict) and ex.get("chinese") and ex.get("vietnamese"):
                rendered.append(f"- Trung: {ex['chinese']}\n  Việt: {ex['vietnamese']}")
        if rendered:
            sections.append("Ví dụ mẫu:\n" + "\n".join(rendered))
    return "\n\n".join(sections)


def build_general_novel_messages(
    *,
    chapter_id: int,
    style_data: dict[str, Any],
    glossary_context_text: str,
    prev_tail_text: str,
    raw_text: str,
) -> list[dict[str, str]]:
    """Build system + user messages for general-purpose literary LLMs."""
    style_block = _format_style_block(style_data)
    system_prompt = (
        "Bạn là dịch giả văn học Trung-Việt chuyên nghiệp.\n\n"
        f"{style_block}\n\n"
        "YÊU CẦU ĐỊNH DẠNG BẮT BUỘC:\n"
        f"1. Dòng 1 của bản dịch bắt buộc là `# Chương {chapter_id}: <Tiêu đề Hán-Việt>` đầy đủ dấu tiếng Việt.\n"
        "2. Dòng 2 để trống; nội dung bắt đầu từ dòng 3.\n"
        "3. Tuyệt đối KHÔNG sót chữ Hán, KHÔNG chú thích song ngữ, KHÔNG thêm lời bình của dịch giả.\n"
        "4. Tuân thủ nghiêm ngặt bảng glossary và KHÔNG dùng bất kỳ từ nào trong `rejected_aliases`.\n"
        "5. Trả lời theo đúng cấu trúc phân cách thuần văn bản sau:\n"
        f"{TRANSLATION_DELIM}\n"
        f"# Chương {chapter_id}: <Tiêu đề Hán-Việt>\n\n"
        "<Nội dung chương đã dịch>\n"
        f"{GLOSSARY_DELIM}\n"
        "<YAML đề xuất thuật ngữ mới nếu có (hoặc để trống)>\n"
    )

    user_parts = [f"### chapter_id: {chapter_id}"]
    if glossary_context_text.strip():
        user_parts.append(
            f"### Glossary Context\n```yaml\n{glossary_context_text.strip()}\n```"
        )
    if prev_tail_text.strip():
        user_parts.append(
            f"### Ngữ cảnh cuối chương trước (prev_tail)\n{prev_tail_text.strip()}"
        )
    user_parts.append(f"### Nguyên tác tiếng Trung\n{raw_text.strip()}")

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def parse_glossary_yaml_proposals(
    raw_yaml: str, *, chapter_id: int = 1
) -> tuple[dict[str, GlossaryTerm], bool]:
    """Parse optional glossary YAML proposals defensively into GlossaryTerm mapping."""
    stripped = raw_yaml.strip()
    if not stripped:
        return {}, False
    fence_match = _FENCE_RE.match(stripped)
    if fence_match:
        stripped = fence_match.group(1).strip()
    if not stripped or stripped in {"{}", "[]", "null", "~"}:
        return {}, False

    try:
        loaded = yaml.safe_load(stripped)
    except yaml.YAMLError:
        return {}, True

    if loaded is None or loaded == {} or loaded == []:
        return {}, False
    if not isinstance(loaded, dict):
        return {}, True

    terms_dict = (
        loaded.get("terms") if isinstance(loaded.get("terms"), dict) else loaded
    )
    proposals: dict[str, GlossaryTerm] = {}
    had_error = False
    for key, val in terms_dict.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if isinstance(val, str) and val.strip():
            proposals[key.strip()] = GlossaryTerm(
                translation=val.strip(),
                category="other",
                source=f"chapter_{chapter_id}_proposal",
            )
            continue
        if isinstance(val, dict) and isinstance(val.get("translation"), str):
            try:
                proposals[key.strip()] = GlossaryTerm(
                    translation=val["translation"].strip(),
                    category=str(val.get("category") or "other"),
                    source=f"chapter_{chapter_id}_proposal",
                    note=val.get("note") if isinstance(val.get("note"), str) else None,
                    narrator_pronoun=(
                        val.get("narrator_pronoun")
                        if isinstance(val.get("narrator_pronoun"), str)
                        else None
                    ),
                    dialogue_pronouns=(
                        val.get("dialogue_pronouns")
                        if isinstance(val.get("dialogue_pronouns"), str)
                        else None
                    ),
                )
            except Exception:
                had_error = True
        else:
            had_error = True
    return proposals, had_error


def parse_general_novel_output(
    raw_output: str, *, chapter_id: int = 1
) -> ParsedGeneralOutput:
    """Strip thinking tags and split translation vs optional glossary YAML."""
    cleaned, thinking_leaked = strip_thinking_blocks(raw_output)
    format_missing = False
    if TRANSLATION_DELIM in cleaned:
        _, after = cleaned.split(TRANSLATION_DELIM, 1)
    else:
        after = cleaned
        format_missing = True

    raw_glossary = ""
    if GLOSSARY_DELIM in after:
        trans_part, raw_glossary = after.split(GLOSSARY_DELIM, 1)
    else:
        trans_part = after

    proposals, yaml_invalid = parse_glossary_yaml_proposals(
        raw_glossary, chapter_id=chapter_id
    )
    return ParsedGeneralOutput(
        translation_text=trans_part.strip(),
        proposals=proposals,
        raw_glossary_yaml=raw_glossary.strip(),
        thinking_leaked=thinking_leaked,
        format_delimiter_missing=format_missing,
        glossary_yaml_invalid=yaml_invalid,
    )


def build_hy_mt_messages(
    *,
    glossary_pairs: list[tuple[str, str]],
    context_snippet: str,
    source_text: str,
    include_header_hint: bool = False,
    chapter_id: int | None = None,
) -> list[dict[str, str]]:
    """Build single user message using Tencent HY-MT terminology + context format."""
    parts: list[str] = []
    if glossary_pairs:
        lines = "\n".join(f"{src} => {tgt}" for src, tgt in glossary_pairs)
        parts.append(f"参考下面的翻译：\n{lines}")
    if context_snippet.strip():
        parts.append(
            f"参考上文语境（仅用于保持人称和语气连贯，不要翻译上文）：\n{context_snippet.strip()}"
        )

    header_rule = ""
    if include_header_hint and chapter_id is not None:
        header_rule = (
            f"第一行输出标题 `# Chương {chapter_id}: <越南语汉越标题>` 并空一行。"
        )

    parts.append(
        "请将下面的中文仙侠小说文本翻译成流畅、古风、自然的越南语，保留原有分段，"
        "严禁夹杂任何中文字符或注释，只输出越南语译文。"
        f"{header_rule}\n\n{source_text.strip()}"
    )
    return [{"role": "user", "content": "\n\n".join(parts)}]
