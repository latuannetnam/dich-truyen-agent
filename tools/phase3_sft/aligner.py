from __future__ import annotations

from dataclasses import dataclass
import math
import re

from dich_truyen_agent.models import GlossaryContext, GlossaryTerm
from dich_truyen_agent.orchestrator.hybrid_quality import (
    FOREIGN_EAST_ASIAN_RE,
    verify_chunk_translation,
)
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars
from tools.phase3_sft.glossary_slice import fold_vi_lookup

_EMDASH_LINE_RE = re.compile(r"^\s*—{2,}\s*$")
_QUOTE_OPEN_CHARS = ("“", "「", "『", '"')
_CHAPTER_HEADER_RE = re.compile(
    r"^\s*#\s*(?:Chương|Chuong)\s+\d+[^\n]*$", re.IGNORECASE
)
_RAW_TITLE_RE = re.compile(r"^\s*第[0-9一二三四五六七八九十百千万零〇两]+[章节回卷]")


@dataclass(frozen=True)
class AlignedChunk:
    """One aligned (raw_chunk, vi_chunk) pair extracted from a multi-chunk chapter."""

    chapter_id: int
    chunk_idx: int
    is_continuation: bool
    raw_text: str
    vi_text: str
    prev_tail_text: str
    mu_chapter: float


def _split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\r?\n+", text) if p.strip()]


def extract_vi_header_and_body_paras(vi_full_text: str) -> tuple[str | None, list[str]]:
    """Split translated chapter into optional `# Chương ...` header line and non-empty body paragraphs."""
    paras = _split_paragraphs(vi_full_text)
    if not paras:
        return None, []
    if _CHAPTER_HEADER_RE.match(paras[0]):
        return paras[0], paras[1:]
    return None, paras


def _boundary_score(
    raw_left: str,
    raw_right: str,
    vi_left: str,
    vi_right: str,
    glossary_pairs: list[tuple[str, str]],
) -> float:
    score = 0.0
    if (_EMDASH_LINE_RE.match(raw_left) and _EMDASH_LINE_RE.match(vi_left)) or (
        _EMDASH_LINE_RE.match(raw_right) and _EMDASH_LINE_RE.match(vi_right)
    ):
        score += 4.0

    if raw_right and vi_right:
        raw_q = raw_right.lstrip().startswith(_QUOTE_OPEN_CHARS)
        vi_q = vi_right.lstrip().startswith(_QUOTE_OPEN_CHARS)
        if raw_q == vi_q:
            score += 1.0

    if glossary_pairs:
        raw_ctx = raw_left + "\n" + raw_right
        vi_folded = fold_vi_lookup(vi_left + "\n" + vi_right)
        present = [(r, v) for r, v in glossary_pairs if r in raw_ctx]
        if present:
            matched = sum(1 for _, v in present if v in vi_folded)
            score += 3.0 * (matched / len(present))
    return score


def align_chunks_to_vi_paragraphs(
    *,
    chapter_id: int,
    raw_chunks: list[str],
    vi_full_text: str,
    glossary_terms: dict[str, GlossaryTerm],
    prev_chapter_tail: str = "",
    continuation_tail_chars: int = 1500,
    ratio_penalty_weight: float = 6.0,
) -> list[AlignedChunk]:
    """Align raw semantic chunks onto monotonic Vietnamese paragraph spans using DP."""
    k = len(raw_chunks)
    if k == 0:
        return []
    header, vi_paras = extract_vi_header_and_body_paras(vi_full_text)
    q_total = len(vi_paras)
    if q_total < k * 3 or not header:
        return []

    if k == 1:
        body = "\n\n".join(vi_paras)
        raw_cjk = max(1, count_cjk_chars(raw_chunks[0]))
        return [
            AlignedChunk(
                chapter_id=chapter_id,
                chunk_idx=0,
                is_continuation=False,
                raw_text=raw_chunks[0].strip(),
                vi_text=f"{header}\n\n{body}",
                prev_tail_text=prev_chapter_tail,
                mu_chapter=len(body) / raw_cjk,
            )
        ]

    # Precompute chunk raw boundary texts (strip chapter title on chunk 0 for CJK accounting).
    chunk_raw_paras: list[list[str]] = []
    chunk_cjks: list[int] = []
    for idx, ch in enumerate(raw_chunks):
        ps = _split_paragraphs(ch)
        if idx == 0 and len(ps) > 1 and _RAW_TITLE_RE.match(ps[0]):
            ps = ps[1:]
        chunk_raw_paras.append(ps)
        chunk_cjks.append(max(1, count_cjk_chars("\n".join(ps))))

    total_raw_cjk = max(1, sum(chunk_cjks))
    prefix_vi_len = [0]
    for p in vi_paras:
        prefix_vi_len.append(prefix_vi_len[-1] + len(p) + 2)
    total_vi_chars = max(1, prefix_vi_len[-1])
    mu_chapter = total_vi_chars / total_raw_cjk

    full_raw = "\n".join(raw_chunks)
    glossary_pairs = [
        (term, fold_vi_lookup(entry.translation))
        for term, entry in glossary_terms.items()
        if term and term in full_raw and entry.translation
    ]

    # Precompute per-paragraph features once per chapter.
    vi_paras_folded = [fold_vi_lookup(p) for p in vi_paras]
    vi_is_emdash = [bool(_EMDASH_LINE_RE.match(p)) for p in vi_paras]
    vi_is_quote = [p.lstrip().startswith(_QUOTE_OPEN_CHARS) for p in vi_paras]

    # DP[m][q]: best score placing first m chunks into vi_paras[0:q]
    neg_inf = -math.inf
    dp: list[list[float]] = [[neg_inf] * (q_total + 1) for _ in range(k + 1)]
    back: list[list[int]] = [[-1] * (q_total + 1) for _ in range(k + 1)]
    dp[0][0] = 0.0
    inv_mu = 1.0 / max(mu_chapter, 1e-6)

    for m in range(1, k + 1):
        raw_cjk_m = chunk_cjks[m - 1]
        inv_raw_cjk_m = 1.0 / raw_cjk_m
        q_min = q_total if m == k else m * 2
        q_max = q_total if m == k else q_total - (k - m) * 2
        boundary_scores: list[float] | None = None
        if m > 1:
            raw_left = chunk_raw_paras[m - 2][-1] if chunk_raw_paras[m - 2] else ""
            raw_right = chunk_raw_paras[m - 1][0] if chunk_raw_paras[m - 1] else ""
            raw_emdash_l = bool(_EMDASH_LINE_RE.match(raw_left))
            raw_emdash_r = bool(_EMDASH_LINE_RE.match(raw_right))
            raw_q = (
                raw_right.lstrip().startswith(_QUOTE_OPEN_CHARS) if raw_right else False
            )
            present_vi_terms = (
                [v for r, v in glossary_pairs if r in (raw_left + "\n" + raw_right)]
                if glossary_pairs
                else []
            )
            n_present = len(present_vi_terms)
            boundary_scores = [0.0] * (q_max - 1)
            for q_start in range((m - 1) * 2, q_max - 1):
                score = 0.0
                if (raw_emdash_l and vi_is_emdash[q_start - 1]) or (
                    raw_emdash_r and vi_is_emdash[q_start]
                ):
                    score += 4.0
                if raw_right and vi_paras[q_start] and raw_q == vi_is_quote[q_start]:
                    score += 1.0
                if n_present:
                    vi_folded = (
                        vi_paras_folded[q_start - 1] + "\n" + vi_paras_folded[q_start]
                    )
                    matched = sum(1 for v in present_vi_terms if v in vi_folded)
                    score += 3.0 * (matched / n_present)
                boundary_scores[q_start] = score

        b_scores_local = boundary_scores
        prev_dp = dp[m - 1]
        cur_dp = dp[m]
        cur_back = back[m]
        for q_end in range(q_min, q_max + 1):
            p_start_min = 0 if m == 1 else (m - 1) * 2
            p_start_max = 0 if m == 1 else q_end - 2
            vi_end_len = prefix_vi_len[q_end]
            best_score = neg_inf
            best_prev = -1
            for q_start in range(p_start_min, p_start_max + 1):
                prev_score = prev_dp[q_start]
                if prev_score == neg_inf:
                    continue
                ratio_m = (vi_end_len - prefix_vi_len[q_start]) * inv_raw_cjk_m
                rel_dev = (ratio_m - mu_chapter) * inv_mu
                fit_score = -ratio_penalty_weight * (rel_dev * rel_dev)
                b_score = 0.0 if b_scores_local is None else b_scores_local[q_start]
                cand = prev_score + fit_score + b_score
                if cand > best_score:
                    best_score = cand
                    best_prev = q_start
            cur_dp[q_end] = best_score
            cur_back[q_end] = best_prev

    if dp[k][q_total] == neg_inf:
        return []

    bounds = [q_total]
    cur = q_total
    for m in range(k, 0, -1):
        prev = back[m][cur]
        bounds.append(prev)
        cur = prev
    bounds.reverse()

    out: list[AlignedChunk] = []
    for idx in range(k):
        body = "\n\n".join(vi_paras[bounds[idx] : bounds[idx + 1]])
        if idx == 0:
            vi_chunk = f"{header}\n\n{body}"
            prev_tail = prev_chapter_tail
        else:
            vi_chunk = body
            prev_body = out[idx - 1].vi_text
            prev_tail = prev_body[-continuation_tail_chars:]
        out.append(
            AlignedChunk(
                chapter_id=chapter_id,
                chunk_idx=idx,
                is_continuation=idx > 0,
                raw_text=raw_chunks[idx].strip(),
                vi_text=vi_chunk,
                prev_tail_text=prev_tail,
                mu_chapter=mu_chapter,
            )
        )
    return out


def filter_aligned_chunk(
    chunk: AlignedChunk,
    glossary_ctx: GlossaryContext,
    *,
    min_ratio: float = 2.60,
    max_ratio: float = 5.80,
    max_rel_deviation: float = 0.30,
) -> tuple[bool, str]:
    """Validate an aligned chunk against ratio, residue, quote, alias, and missing-term gates."""
    if FOREIGN_EAST_ASIAN_RE.search(chunk.vi_text):
        return False, "foreign_east_asian_residue"
    body = chunk.vi_text
    if not chunk.is_continuation:
        _, paras = extract_vi_header_and_body_paras(chunk.vi_text)
        body = "\n\n".join(paras)
    raw_cjk = max(1, count_cjk_chars(chunk.raw_text))
    ratio = len(body.strip()) / raw_cjk
    if ratio < min_ratio or ratio > max_ratio:
        return False, "ratio_out_of_bounds"
    if chunk.mu_chapter > 0:
        rel_dev = abs(ratio - chunk.mu_chapter) / chunk.mu_chapter
        if rel_dev > max_rel_deviation:
            return False, "ratio_deviation"

    ver = verify_chunk_translation(
        chunk.raw_text,
        chunk.vi_text,
        glossary_ctx,
        is_continuation=chunk.is_continuation,
        chapter_id=chunk.chapter_id,
    )
    if not ver.header_ok:
        return False, "bad_header"
    if ver.quote_unbalanced:
        return False, "quote_unbalanced"
    if ver.rejected_alias_count > 0:
        return False, "rejected_alias"
    if ver.cjk_char_count > 0:
        return False, "foreign_east_asian_residue"
    if len(ver.missing_terms) > 1:
        return False, "too_many_missing_terms"
    return True, "ok"
