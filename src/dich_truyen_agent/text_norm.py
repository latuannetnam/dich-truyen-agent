from __future__ import annotations

import re

CJK_IDEOGRAPH_RE = re.compile(r"[\u4e00-\u9fff]")

EAST_ASIAN_SCRIPT_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"  # CJK Unified + Ext A + Compat
    r"\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff"  # Hangul
    r"\u3040-\u309f\u30a0-\u30ff\u31f0-\u31ff]"  # Hiragana + Katakana
)
BALANCED_RESIDUE_RE = re.compile(
    EAST_ASIAN_SCRIPT_RE.pattern
    + r"|[\u3000-\u303f\uff00-\uffef\U00020000-\U0002FA1F\U00030000-\U0003347F"
    r"\U0001aff0-\U0001afff\U0001b000-\U0001b16f]"
)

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
_URL_RE = re.compile(r"https?://[^\s\"”’<>()\[\]{}]+")
_ELLIPSIS_RUN_RE = re.compile(r"(?:\.{3,}|…)+")
_ELLIPSIS_AFTER_SPACE_RE = re.compile(r"…([^\s\n\r\"”’')\]}.,;!?])")
_PUNCT_SPACING_RE = re.compile(
    r"([;!?]|[,.:](?!\d)|(?<!\d)[,.:])(?!//)([^\s\n\r\"”’')\]}.,;!?])"
)
_INTRAWORD_APOSTROPHE_RE = re.compile(r"(?<=\w)'(?=\w)")
_ORPHAN_TRAILER_LINE_RE = re.compile(r"^\s*(?:(?:[….\-*=~_—][ \t]*){2,}|…|\(\s*\))\s*$")


def _convert_paired_quotes(
    line: str, quote_char: str, open_quote: str, close_quote: str
) -> str:
    """Convert per-line even-count straight quotes into curly quotes."""
    count = line.count(quote_char)
    if count < 2 or count % 2 != 0:
        return line
    is_open = True
    chars: list[str] = []
    for ch in line:
        if ch == quote_char:
            chars.append(open_quote if is_open else close_quote)
            is_open = not is_open
        else:
            chars.append(ch)
    return "".join(chars)


def _normalize_single_quotes_line(line: str) -> str:
    """Convert balanced straight single quotes while protecting intra-word apostrophes."""
    if "'" not in line:
        return line
    sentinel = "\x00APOS\x00"
    while sentinel in line:
        sentinel = f"\x00{sentinel}\x00"
    protected = _INTRAWORD_APOSTROPHE_RE.sub(sentinel, line)
    converted = _convert_paired_quotes(protected, "'", "‘", "’")
    return converted.replace(sentinel, "'")


def _strip_orphan_trailing_dividers(body_lines: list[str]) -> list[str]:
    """Strip orphan divider lines (and trailing blank padding around them) only at chapter end."""
    stripped_any_trailer = False
    while len(body_lines) > 2:
        last = body_lines[-1]
        if _ORPHAN_TRAILER_LINE_RE.match(last):
            body_lines.pop()
            stripped_any_trailer = True
        elif not last.strip():
            # Peek past trailing blank lines to catch dividers followed by blank newlines.
            idx_nonblank = len(body_lines) - 1
            while idx_nonblank >= 2 and not body_lines[idx_nonblank].strip():
                idx_nonblank -= 1
            if idx_nonblank >= 2 and _ORPHAN_TRAILER_LINE_RE.match(
                body_lines[idx_nonblank]
            ):
                del body_lines[idx_nonblank:]
                stripped_any_trailer = True
            else:
                break
        else:
            break
    if stripped_any_trailer:
        while len(body_lines) > 2 and not body_lines[-1].strip():
            body_lines.pop()
    return body_lines


def normalize_cjk_punctuation(text: str) -> str:
    """Normalize fullwidth CJK punctuation and Kindle typography deterministically."""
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
            raw_url = match.group(0)
            trailing = ""
            while raw_url and (
                raw_url[-1] in ".,;:!?"
                or (raw_url[-1] == "'" and raw_url.count("'") % 2 == 1)
            ):
                trailing = raw_url[-1] + trailing
                raw_url = raw_url[:-1]
            if not raw_url or raw_url in ("http://", "https://"):
                return match.group(0)
            token = f"\x00URL{len(urls)}\x00"
            while token in converted:
                token = f"\x00{token}\x00"
            urls.append((token, raw_url))
            return token + trailing

        converted = _URL_RE.sub(_stash_url, converted)
        # Convert straight quotes before punctuation spacing so colons before quotes stay idempotent.
        converted = _convert_paired_quotes(converted, '"', "“", "”")
        converted = _normalize_single_quotes_line(converted)
        converted = _ELLIPSIS_RUN_RE.sub("…", converted)
        converted = _ELLIPSIS_AFTER_SPACE_RE.sub(r"… \1", converted)
        converted = _PUNCT_SPACING_RE.sub(r"\1 \2", converted)
        for token, url in urls:
            converted = converted.replace(token, url, 1)
        out.append(converted)

    body_lines = _strip_orphan_trailing_dividers("".join(out).splitlines())
    result = "\n".join(body_lines)
    if text.endswith("\n"):
        result += "\n"
    return result


def _unwrap_balanced_emphasis(text: str) -> str:
    """Strip balanced outer bold/italic wrappers when present."""
    stripped = text.strip()
    for marker in ("**", "__", "*", "_"):
        if (
            len(stripped) > len(marker) * 2
            and stripped.startswith(marker)
            and stripped.endswith(marker)
        ):
            return stripped[len(marker) : -len(marker)].strip()
    return stripped


def normalize_staged_chapter_header(text: str, chapter_id: int) -> str:
    """Safely normalize safe chapter header formatting variants without altering mismatched chapter IDs."""
    if not text or not text.strip():
        return text

    trailing_newline = text.endswith(("\n", "\r"))
    cleaned = text.lstrip("\ufeff")
    lines = cleaned.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return text

    header_re = re.compile(rf"^(Chương|Chuong)\s+{chapter_id}(?!\d)(.*)$")
    candidate = _unwrap_balanced_emphasis(lines[0])
    candidate = re.sub(r"^#+\s*", "", candidate)
    candidate = _unwrap_balanced_emphasis(candidate)
    match = header_re.match(candidate)
    if match is not None:
        lines[0] = f"# {match.group(1)} {chapter_id}{match.group(2).rstrip()}"

    if (
        re.match(rf"^# (?:Chương|Chuong) {chapter_id}(?!\d)", lines[0])
        and len(lines) >= 2
    ):
        if lines[1].strip() != "":
            lines.insert(1, "")
        elif lines[1] != "":
            lines[1] = ""

    result = "\n".join(lines)
    if trailing_newline:
        result += "\n"
    return result
