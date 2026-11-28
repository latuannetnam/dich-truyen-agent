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
        "《": "“",
        "》": "”",
        "〈": "‘",
        "〉": "’",
        "（": "(",
        "）": ")",
        "【": "[",
        "】": "]",
        "〖": "[",
        "〗": "]",
        "〔": "(",
        "〕": ")",
        "～": "~",
        "\u3000": " ",
    }
)

_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([,.;:!?])")
_URL_RE = re.compile(r"https?://[^\s\"”’'<>()\[\]{}]+(?<![.,;:!?])")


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

        urls: list[tuple[str, str]] = []

        def _stash_url(match: re.Match[str]) -> str:
            token = f"\x00URL{len(urls)}\x00"
            while token in converted:
                token = f"\x00{token}\x00"
            urls.append((token, match.group(0)))
            return token

        converted = _URL_RE.sub(_stash_url, converted)
        converted = re.sub(
            r"([;!?]|[,.:](?!\d)|(?<!\d)[,.:])(?!//)([^\s\n\r\"”’')\]}.,;!?])",
            r"\1 \2",
            converted,
        )
        for token, url in urls:
            converted = converted.replace(token, url, 1)
        out.append(converted)
    return "".join(out)
