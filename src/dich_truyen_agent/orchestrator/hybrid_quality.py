from __future__ import annotations

from dataclasses import dataclass, field
import logging
import math
from pathlib import Path
import re
from typing import Any

import jieba
import jieba.posseg as pseg
import yaml

from dich_truyen_agent.glossary import _find_phrase_lines, find_rejected_alias_usages
from dich_truyen_agent.models import GlossaryContext
from dich_truyen_agent.qa import _find_archaic_modern_pronoun_hits
from dich_truyen_agent.storage import atomic_write_text
from dich_truyen_agent.text_norm import CJK_IDEOGRAPH_RE

jieba.setLogLevel(logging.WARNING)

_DUP_HEADER_RE = re.compile(r"^\s*#\s*(?:Chương|Chuong)\b[^\n]*\r?\n+", re.IGNORECASE)
_QUOTE_PAIRS = (("“", "”"), ("「", "」"), ("『", "』"))
_DOUBLE_QUOTE_CHARS = frozenset(('"', "“", "”"))
_MAX_QUOTE_BAD_LINES = 6
_PROPER_NOUN_POS = frozenset({"nr", "ns", "nz", "nt"})
_CLASSIFIER_TOKENS = frozenset(
    {
        "huyện",
        "trấn",
        "thành",
        "thôn",
        "làng",
        "xóm",
        "ngõ",
        "hẻm",
        "phố",
        "quận",
        "châu",
        "phủ",
        "quốc",
        "nước",
        "sông",
        "hồ",
        "núi",
        "sơn",
        "đảo",
        "đỉnh",
        "phong",
        "cốc",
        "điện",
        "các",
        "gác",
        "lâu",
        "lầu",
        "tháp",
        "đài",
        "quán",
        "miếu",
        "đền",
        "tông",
        "môn",
        "phái",
        "giáo",
        "bang",
        "hội",
        "cảnh",
        "kiếm",
        "đao",
        "trượng",
        "ấn",
        "phù",
        "trận",
        "quyết",
        "pháp",
        "họ",
        "thị",
    }
)
ADHERENCE_WARNINGS_REL = Path("reports") / "glossary-adherence-warnings.yaml"


@dataclass
class GlossaryAdherenceResult:
    """Result of deterministic glossary presence validation on translated text."""

    ok: bool
    missing_terms: list[dict[str, str]] = field(default_factory=list)


@dataclass
class ChunkVerificationResult:
    """Per-chunk structural, length, quote-balance, and adherence gate outcome."""

    ok: bool
    length_ratio_ok: bool = True
    cjk_char_count: int = 0
    quote_unbalanced: bool = False
    rejected_alias_count: int = 0
    modern_pronoun_hits: int = 0
    bad_lines: list[dict[str, Any]] = field(default_factory=list)
    missing_terms: list[dict[str, str]] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)


def _cjk_count(text: str) -> int:
    return len(CJK_IDEOGRAPH_RE.findall(text))


def _update_quote_depth(text: str, depth: dict[str, int]) -> None:
    for open_q, close_q in _QUOTE_PAIRS:
        depth[open_q] = max(
            0, depth.get(open_q, 0) + text.count(open_q) - text.count(close_q)
        )


def _split_paragraphs_for_chunking(
    raw_text: str, target_cjk: int
) -> tuple[list[str], str]:
    paragraphs = raw_text.split("\n\n")
    max_para = int(target_cjk * 1.25)
    if any(_cjk_count(p) > max_para and "\n" in p for p in paragraphs):
        expanded: list[str] = []
        for p in paragraphs:
            if _cjk_count(p) > max_para and "\n" in p:
                expanded.extend(p.split("\n"))
            else:
                expanded.append(p)
        return expanded, "\n"
    return paragraphs, "\n\n"


def split_chapter_into_semantic_chunks(
    raw_text: str, target_cjk: int = 4000
) -> list[str]:
    """Split raw Chinese text into balanced paragraph chunks without breaking open dialogue."""
    if not raw_text:
        return []
    total_cjk = _cjk_count(raw_text)
    if total_cjk <= target_cjk:
        return [raw_text]

    n_chunks = max(2, math.ceil(total_cjk / target_cjk))
    units, sep = _split_paragraphs_for_chunking(raw_text, target_cjk)
    if len(units) <= 1:
        return [raw_text]

    unit_cjk = [_cjk_count(u) for u in units]
    prefix: list[int] = [0]
    for c in unit_cjk:
        prefix.append(prefix[-1] + c)

    safe_boundaries: list[int] = []
    depth: dict[str, int] = {}
    for idx, u in enumerate(units[:-1], start=1):
        _update_quote_depth(u, depth)
        if all(v == 0 for v in depth.values()):
            safe_boundaries.append(idx)

    # Fallback if source has unbalanced quotes throughout
    candidates = (
        safe_boundaries
        if len(safe_boundaries) >= n_chunks - 1
        else list(range(1, len(units)))
    )
    ideal = total_cjk / n_chunks
    chosen: list[int] = []
    prev_cut = 0
    for k in range(1, n_chunks):
        target_pos = k * ideal
        remaining_needed = n_chunks - 1 - k
        eligible = [
            b
            for b in candidates
            if b > prev_cut
            and len([c for c in candidates if c > b]) >= remaining_needed
        ]
        if not eligible:
            break
        best = min(eligible, key=lambda b: abs(prefix[b] - target_pos))
        chosen.append(best)
        prev_cut = best

    chunks: list[str] = []
    start = 0
    for cut in chosen:
        chunks.append(sep.join(units[start:cut]))
        start = cut
    chunks.append(sep.join(units[start:]))
    return [c for c in chunks if c]


def strip_duplicate_continuation_header(text: str) -> str:
    """Strip an accidentally repeated '# Chương ...' heading from continuation chunks."""
    return _DUP_HEADER_RE.sub("", text, count=1)


def _has_valid_curly_nesting(line: str, quote_positions: list[int]) -> bool:
    depth = 0
    for pos in quote_positions:
        depth += 1 if line[pos] == "“" else -1
        if depth < 0:
            return False
    return depth == 0


def normalize_chunk_quotes(text: str) -> str:
    """Fix mixed/inverted double quotes per line while converting valid nested quotes to single curly quotes."""
    lines = text.splitlines(keepends=True)
    if not lines:
        return text
    out: list[str] = []
    for idx, line in enumerate(lines):
        if idx == 0 and line.lstrip().startswith("# "):
            out.append(line)
            continue
        quote_positions = [i for i, ch in enumerate(line) if ch in _DOUBLE_QUOTE_CHARS]
        if len(quote_positions) < 2 or len(quote_positions) % 2 != 0:
            out.append(line)
            continue
        chars = list(line)
        if '"' not in line and _has_valid_curly_nesting(line, quote_positions):
            depth = 0
            for pos in quote_positions:
                if chars[pos] == "“":
                    chars[pos] = "“" if depth == 0 else "‘"
                    depth += 1
                else:
                    depth -= 1
                    chars[pos] = "”" if depth == 0 else "’"
            out.append("".join(chars))
            continue
        for quote_idx, pos in enumerate(quote_positions):
            chars[pos] = "“" if quote_idx % 2 == 0 else "”"
        out.append("".join(chars))
    return "".join(out)


def _is_term_satisfied(expected: str, vi_folded: str) -> bool:
    """Match expected translation directly, or via >=2-word stem when a >=3-word term has an edge classifier."""
    folded = expected.casefold().strip()
    if not folded:
        return True
    if folded in vi_folded:
        return True
    words = folded.split()
    if len(words) >= 3:
        if words[0] in _CLASSIFIER_TOKENS and " ".join(words[1:]) in vi_folded:
            return True
        if words[-1] in _CLASSIFIER_TOKENS and " ".join(words[:-1]) in vi_folded:
            return True
    return False


def check_glossary_adherence(
    raw_text: str,
    translated_text: str,
    glossary_context: GlossaryContext,
) -> GlossaryAdherenceResult:
    """Check that multi-char non-'other' glossary terms present in raw appear in translation."""
    vi_folded = translated_text.casefold()
    candidates = [
        (src_term, ctx_term)
        for src_term, ctx_term in glossary_context.terms.items()
        if len(src_term) > 1 and ctx_term.category != "other" and src_term in raw_text
    ]
    masked_raw = raw_text
    active_terms: set[str] = set()
    for src_term, ctx_term in sorted(
        candidates, key=lambda item: (-len(item[0]), item[0])
    ):
        if src_term not in masked_raw:
            continue
        active_terms.add(src_term)
        expected = ctx_term.translation
        if expected and _is_term_satisfied(expected, vi_folded):
            masked_raw = masked_raw.replace(src_term, "□" * len(src_term))

    proper_2char: set[str] | None = None
    missing: list[dict[str, str]] = []
    for src_term, ctx_term in candidates:
        if src_term not in active_terms:
            continue
        expected = ctx_term.translation
        if _is_term_satisfied(expected, vi_folded):
            continue
        if len(src_term) == 2 and not ctx_term.is_canonical:
            if proper_2char is None:
                proper_2char = {
                    pair.word
                    for pair in pseg.cut(masked_raw)
                    if len(pair.word) == 2 and pair.flag in _PROPER_NOUN_POS
                }
            if src_term not in proper_2char:
                continue
        idx = raw_text.find(src_term)
        start = max(0, idx - 40)
        end = min(len(raw_text), idx + len(src_term) + 40)
        snippet = raw_text[start:end].replace("\n", " ").strip()
        missing.append({"term": src_term, "expected": expected, "snippet": snippet})
    return GlossaryAdherenceResult(ok=not missing, missing_terms=missing)


def verify_chunk_translation(
    raw_text: str,
    translated_text: str,
    glossary_context: GlossaryContext,
    *,
    is_continuation: bool = False,
    style_tone: str = "",
) -> ChunkVerificationResult:
    """Run deterministic residue, length-ratio, quote-balance, alias, style, and adherence checks on one chunk."""
    lines = translated_text.splitlines()
    bad_lines: list[dict[str, Any]] = []
    bad_by_no: dict[int, dict[str, Any]] = {}

    def _queue_bad_line(line_no: int, reason: str) -> None:
        if not (1 <= line_no <= len(lines)):
            return
        existing = bad_by_no.get(line_no)
        if existing is not None:
            if reason not in existing["reason"].split(";"):
                existing["reason"] = f"{existing['reason']};{reason}"
            return
        entry = {
            "line": line_no,
            "before": lines[line_no - 2] if line_no >= 2 else "",
            "text": lines[line_no - 1],
            "after": lines[line_no] if line_no < len(lines) else "",
            "reason": reason,
        }
        bad_by_no[line_no] = entry
        bad_lines.append(entry)

    cjk_count = 0
    for match in CJK_IDEOGRAPH_RE.finditer(translated_text):
        cjk_count += 1
        line_no = translated_text[: match.start()].count("\n") + 1
        if line_no not in bad_by_no:
            _queue_bad_line(line_no, f"cjk_residue:{match.group()}")

    raw_cjk = _cjk_count(raw_text)
    raw_len = len(raw_text.strip())
    length_ratio_ok = True
    reasons: list[str] = []
    if not translated_text.strip():
        length_ratio_ok = False
        reasons.append("empty_translation")
    elif raw_cjk >= 200 and raw_len > 0:
        ratio = len(translated_text.strip()) / raw_len
        if ratio < 1.5 or ratio > 6.0:
            length_ratio_ok = False
            reasons.append(f"length_ratio:{ratio:.2f}")

    curly_unbalanced = translated_text.count("“") != translated_text.count("”")
    straight_unbalanced = translated_text.count('"') % 2 != 0
    quote_unbalanced = curly_unbalanced or straight_unbalanced
    if curly_unbalanced:
        reasons.append("unbalanced_curly_quotes")
    if straight_unbalanced:
        reasons.append("unbalanced_straight_quotes")
    if quote_unbalanced:
        quote_lines_queued = 0
        for line_no, line in enumerate(lines, start=1):
            total_quotes = sum(1 for ch in line if ch in _DOUBLE_QUOTE_CHARS)
            if total_quotes % 2 != 0 or line.count("“") != line.count("”"):
                _queue_bad_line(line_no, "unbalanced_quotes")
                quote_lines_queued += 1
                if quote_lines_queued >= _MAX_QUOTE_BAD_LINES:
                    break
    if cjk_count > 0:
        reasons.append(f"cjk_residue:{cjk_count}")

    alias_usages = find_rejected_alias_usages(glossary_context, translated_text)
    rejected_alias_count = len(alias_usages)
    for usage in alias_usages:
        alias = usage["rejected_alias"]
        reasons.append(f"rejected_alias:{alias}")
        for match_info in _find_phrase_lines(translated_text, alias):
            _queue_bad_line(match_info["line"], f"rejected_alias:{alias}")

    modern_pronoun_count = 0
    if style_tone == "archaic":
        # _find_archaic_modern_pronoun_hits skips line 1 assuming a chapter header;
        # prepend a blank line for continuation chunks so line 1 prose is checked too.
        pronoun_hits = _find_archaic_modern_pronoun_hits(
            f"\n{translated_text}" if is_continuation else translated_text
        )
        modern_pronoun_count = len(pronoun_hits)
        for raw_line_no, phrase, _snippet in pronoun_hits:
            line_no = raw_line_no - 1 if is_continuation else raw_line_no
            reasons.append(f"modern_pronoun:{phrase}")
            _queue_bad_line(line_no, f"modern_pronoun:{phrase}")

    adherence = check_glossary_adherence(raw_text, translated_text, glossary_context)
    if not adherence.ok:
        reasons.append(f"glossary_adherence_missing:{len(adherence.missing_terms)}")

    ok = (
        length_ratio_ok
        and cjk_count == 0
        and not quote_unbalanced
        and rejected_alias_count == 0
        and modern_pronoun_count == 0
        and adherence.ok
    )
    return ChunkVerificationResult(
        ok=ok,
        length_ratio_ok=length_ratio_ok,
        cjk_char_count=cjk_count,
        quote_unbalanced=quote_unbalanced,
        rejected_alias_count=rejected_alias_count,
        modern_pronoun_hits=modern_pronoun_count,
        bad_lines=bad_lines,
        missing_terms=adherence.missing_terms,
        reasons=reasons,
    )


def record_adherence_warning(
    workspace_root: Path, chapter_id: int, missing_terms: list[dict[str, str]]
) -> None:
    """Persist accepted <=2 missing-term adherence warnings for qa.py to surface."""
    if not missing_terms:
        return
    path = Path(workspace_root) / ADHERENCE_WARNINGS_REL
    data: dict[str, Any] = {}
    if path.is_file():
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    entries = data.get("chapters")
    if not isinstance(entries, dict):
        entries = {}
        data["chapters"] = entries
    entries[str(chapter_id)] = missing_terms
    atomic_write_text(
        path,
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
    )


def clear_adherence_warning(workspace_root: Path, chapter_id: int) -> None:
    """Remove any stale adherence warning entry for chapter_id atomically."""
    path = Path(workspace_root) / ADHERENCE_WARNINGS_REL
    if not path.is_file():
        return
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(loaded, dict):
        return
    entries = loaded.get("chapters")
    if not isinstance(entries, dict):
        return
    key = str(chapter_id)
    if key not in entries:
        return
    del entries[key]
    if entries:
        atomic_write_text(
            path,
            yaml.safe_dump(loaded, allow_unicode=True, sort_keys=False),
        )
    else:
        path.unlink(missing_ok=True)


def load_adherence_warnings(workspace_root: Path) -> dict[int, list[dict[str, str]]]:
    """Load persisted hybrid glossary adherence warnings keyed by chapter_id."""
    path = Path(workspace_root) / ADHERENCE_WARNINGS_REL
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    raw = loaded.get("chapters") if isinstance(loaded, dict) else None
    if not isinstance(raw, dict):
        return {}
    out: dict[int, list[dict[str, str]]] = {}
    for k, v in raw.items():
        try:
            cid = int(k)
        except (TypeError, ValueError):
            continue
        if isinstance(v, list) and v:
            out[cid] = v
    return out
