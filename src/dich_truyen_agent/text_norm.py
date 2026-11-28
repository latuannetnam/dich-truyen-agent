from __future__ import annotations

import re

CJK_IDEOGRAPH_RE = re.compile(r"[\u4e00-\u9fff]")

_PUNCT_MAP = str.maketrans(
    {
        "，": ", ",
        "。": ".",
        "！": "!",
        "？": "?",
        "；": ";",
        "：": ":",
        "、": ", ",
        "「": "“",
        "」": "”",
        "『": "‘",
        "』": "’",
        "（": "(",
        "）": ")",
    }
)

_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([,.;:!?])")


def normalize_cjk_punctuation(text: str) -> str:
    """Normalize fullwidth CJK punctuation into standard Vietnamese publishing punctuation."""
    lines = text.splitlines(keepends=True)
    if not lines:
        return text
    out: list[str] = []
    for idx, line in enumerate(lines):
        if idx == 0 and line.lstrip().startswith("# "):
            out.append(line.translate(_PUNCT_MAP))
            continue
        converted = line.translate(_PUNCT_MAP)
        converted = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", converted)
        converted = re.sub(r"([,.;:!?])([^\s\n\r\"”’)\]}.,!?])", r"\1 \2", converted)
        out.append(converted)
    return "".join(out)
