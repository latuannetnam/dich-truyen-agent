"""Bounded, content-free Chinese source feature extraction for v2.12 routing.

This module MUST NOT import from ``tools/``. Callers pass pre-filtered exclusion
sets explicitly into :func:`allowed_ids` before reading files.
"""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
import json
import re
from statistics import median
from typing import Any
import unicodedata

from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars

FEATURE_VERSION = "v2130-features-v1"
WINDOW_SIZE = 20
LEXICON_SOURCE = "v2120-public-linguistic-cues-v2"

GROUP_ORDER: tuple[str, ...] = (
    "classical",
    "sentence_structure",
    "entities",
    "dialogue",
    "length",
    "subject_omission",
    "special_structure",
)

GROUP_SIGNALS: dict[str, tuple[str, ...]] = {
    "classical": ("classical_cues_per_1k",),
    "sentence_structure": ("p90_cjk_per_sentence", "avg_clauses_per_sentence"),
    "entities": ("distinct_entities_per_1k", "novel_entities_per_1k"),
    "dialogue": ("speaker_turns_per_1k", "dialogue_titles_per_1k"),
    "length": ("median_cjk_per_chapter", "iqr_over_median"),
    "subject_omission": ("omitted_subject_rate",),
    "special_structure": ("special_structure_per_1k",),
}

# Curated multi-character classical markers and literary idioms (single-character
# particles shared with modern/comedic webnovels are intentionally excluded).
CLASSICAL_CUES: tuple[str, ...] = (
    "之所以",
    "何以为",
    "无乃",
    "岂非",
    "莫非",
    "况且",
    "抑或",
    "然则",
    "是以",
    "故而",
    "且夫",
    "盖闻",
    "嗟夫",
    "呜呼",
    "殊不知",
    "不亦乐乎",
    "一言以蔽之",
    "由此观之",
    "若非",
    "倘若",
    "惟有",
    "毋庸",
    "庶几",
    "犹自",
    "尚且",
    "岂敢",
    "何妨",
    "安能",
    "焉能",
    "孰能",
    "毋宁",
    "罔顾",
    "须知",
    "诚然",
    "纵使",
    "虽则",
    "若夫",
    "乃尔",
    "如斯",
    "尔等",
    "汝辈",
    "吾辈",
    "老夫",
    "贫道",
    "在下",
    "阁下",
    "某家",
    "本座",
    "诸位",
    "列位",
    "之乎者也",
    "不可胜数",
    "蔚为大观",
    "一蹴而就",
    "事倍功半",
    "微不足道",
    "匪夷所思",
    "置若罔闻",
    "胸有成竹",
    "水落石出",
    "运筹帷幄",
    "未尝",
    "何尝",
    "方才",
)

# Remove duplicates while preserving longest-first order for greedy matching.
_CLASSICAL_CUES_SORTED: tuple[str, ...] = tuple(
    sorted(set(CLASSICAL_CUES), key=lambda s: (-len(s), s))
)

DIALOGUE_TITLES: tuple[str, ...] = (
    "前辈",
    "晚辈",
    "道友",
    "师兄",
    "师姐",
    "师弟",
    "师妹",
    "师尊",
    "师父",
    "师叔",
    "师伯",
    "宗主",
    "掌门",
    "长老",
    "太上",
    "真人",
    "真君",
    "仙子",
    "老祖",
    "陛下",
    "殿下",
    "大人",
    "公子",
    "姑娘",
    "小姐",
    "老爷",
    "夫人",
    "先生",
    "阁下",
    "将军",
    "太守",
    "县令",
    "少主",
    "家主",
    "族长",
    "执事",
    "堂主",
    "护法",
    "盟主",
    "老夫",
    "贫道",
    "本座",
    "小友",
    "小子",
    "老朽",
    "在下",
    "施主",
    "大师",
)

SPEECH_VERB_CUES: tuple[str, ...] = (
    "说道",
    "问道",
    "答道",
    "笑道",
    "冷笑道",
    "沉声道",
    "轻声道",
    "朗声道",
    "怒道",
    "喝道",
    "叹道",
    "低声道",
    "开口道",
    "缓缓道",
    "淡淡道",
    "接口道",
    "接着道",
    "回道",
    "哼道",
    "嘀咕道",
    "喃喃道",
    "高声道",
    "道：",
    "问：",
    "说：",
)

_NOTICE_TITLE_RE = re.compile(
    r"(?:请假|通知|公告|感言|说明|单章|更新|致歉|求票|求订阅|作者有话说|番外说明|停更|加更|推书|祝大家|聊聊|汇报|说一下|推本|完结感言|补更|欠更|卡文|整理大纲)"
)
_NOTICE_BODY_RE = re.compile(
    r"(?:请假|今天.*更新|明日.*更新|上架感言|完结感言|推荐票|月票|求订阅|感谢.*打赏|读者老爷|兄弟们|本书|各位书友|修改一下|停更|补更|欠更|卡文|整理大纲|推本|月初|月底|汇报|说一下|聊聊)"
)
_TRANSLIT_DOT_RE = re.compile(
    r"[\u4e00-\u9fff]{1,10}[·・•][\u4e00-\u9fff]{1,10}(?:[·・•][\u4e00-\u9fff]{1,10})*"
)
_FOREIGN_POS = frozenset({"nrt", "nrfg"})
_QUOTE_BLOCK_RE = re.compile(r"[“「『\"]([^”」』\"]{1,600})[”」』\"]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?…])(?:[”’」』\"'》）\)\]]*)")
_CLAUSE_SPLIT_RE = re.compile(r"[，；,;]+")
_ALLUSION_RE = re.compile(r"《[^》]{1,24}》|〔[^〕]{1,24}〕")
_CLASSICAL_PATTERN = re.compile("|".join(re.escape(c) for c in _CLASSICAL_CUES_SORTED))
_DIALOGUE_TITLE_PATTERN = re.compile(
    "|".join(re.escape(t) for t in sorted(set(DIALOGUE_TITLES), key=len, reverse=True))
)
_SPEECH_CUE_PATTERN = re.compile(
    "|".join(re.escape(v) for v in sorted(set(SPEECH_VERB_CUES), key=len, reverse=True))
)

LEXICON_DIGEST: str = sha256(
    json.dumps(
        {
            "source": LEXICON_SOURCE,
            "feature_version": FEATURE_VERSION,
            "classical": list(_CLASSICAL_CUES_SORTED),
            "dialogue_titles": list(DIALOGUE_TITLES),
            "speech_verbs": list(SPEECH_VERB_CUES),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()

_SUBJECT_POS_PREFIXES = ("n", "r")
_VERB_POS_PREFIXES = ("v",)


def _normalize_with_offsets(text: str) -> tuple[str, list[int]]:
    """Return NFC-normalized copy and start-offset map into original string."""
    out_chars: list[str] = []
    offsets: list[int] = []
    for idx, ch in enumerate(text):
        norm = unicodedata.normalize("NFC", ch)
        for nc in norm:
            out_chars.append(nc)
            offsets.append(idx)
    # Re-run NFC across the whole text only if combining sequences span neighbors.
    joined = "".join(out_chars)
    nfc = unicodedata.normalize("NFC", joined)
    if nfc == joined:
        return nfc, offsets
    # Fallback monotone offset map
    mapped: list[int] = []
    n_orig = max(1, len(text))
    n_nfc = max(1, len(nfc))
    for i in range(len(nfc)):
        mapped.append(min(n_orig - 1, (i * n_orig) // n_nfc))
    return nfc, mapped


def allowed_ids(ids: list[int], excluded: set[int]) -> list[list[int]]:
    """Split sorted valid chapter IDs into contiguous runs without crossing gaps."""
    kept = sorted({int(i) for i in ids if int(i) not in excluded})
    if not kept:
        return []
    runs: list[list[int]] = [[kept[0]]]
    for cid in kept[1:]:
        if cid == runs[-1][-1] + 1:
            runs[-1].append(cid)
        else:
            runs.append([cid])
    return runs


def read_allowed_chapters(
    ids: list[int],
    excluded: set[int],
    reader: Callable[[int], tuple[str, str]],
) -> tuple[list[tuple[int, str]], int]:
    """Read only permitted IDs in contiguous runs, deduplicating identical SHA-256."""
    seen_hashes: set[str] = set()
    rows: list[tuple[int, str]] = []
    duplicates = 0
    for run in allowed_ids(ids, excluded):
        for cid in run:
            text, digest = reader(cid)
            actual = sha256(text.encode("utf-8")).hexdigest()
            if digest and digest != actual:
                raise ValueError(f"hash mismatch for chapter {cid}")
            if actual in seen_hashes:
                duplicates += 1
                continue
            seen_hashes.add(actual)
            rows.append((cid, text))
    return rows, duplicates


def _is_probable_author_note(text: str) -> bool:
    """Conservatively classify pure author notices; ambiguous texts remain prose."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    title = lines[0]
    body = "\n".join(lines[1:]) if len(lines) > 1 else ""
    body_cjk = count_cjk_chars(body)
    if body_cjk > 450:
        return False
    if not _NOTICE_TITLE_RE.search(title):
        return False
    if not body or not _NOTICE_BODY_RE.search(body):
        return False
    # If significant dialogue appears, treat conservatively as prose.
    if len(_QUOTE_BLOCK_RE.findall(body)) >= 2:
        return False
    return True


def _split_sentences(text: str) -> list[str]:
    """Split on sentence terminators while keeping closing dialogue quotes attached."""
    pieces: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        start = 0
        for m in _SENTENCE_SPLIT_RE.finditer(line):
            end = m.end()
            seg = line[start:end].strip()
            if seg and count_cjk_chars(seg) > 0:
                pieces.append(seg)
            start = end
        tail = line[start:].strip()
        if tail and count_cjk_chars(tail) > 0:
            pieces.append(tail)
    return pieces


def _weighted_percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise ValueError("empty values")
    idx = int(len(ordered) * pct)
    if idx >= len(ordered):
        idx = len(ordered) - 1
    if len(ordered) * pct == idx and idx > 0:
        return ordered[idx - 1]
    return ordered[idx]


def _iqr_over_median(values: list[float]) -> float | None:
    if not values:
        return None
    med = float(median(values))
    if med <= 0:
        return None
    if len(values) < 2:
        return 0.0
    q1 = _weighted_percentile(values, 0.25)
    q3 = _weighted_percentile(values, 0.75)
    return (q3 - q1) / med


def _count_classical_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _CLASSICAL_PATTERN.finditer(text)]


def _overlaps_any(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    for s, e in spans:
        if start < e and s < end:
            return True
    return False


def _detect_special_structure_count(
    text: str, classical_spans: list[tuple[int, int]]
) -> int:
    """Count poetry/couplet blocks and allusions, excluding classical cue overlaps."""
    count = 0
    for m in _ALLUSION_RE.finditer(text):
        if not _overlaps_any(m.start(), m.end(), classical_spans):
            count += 1
    # Detect consecutive short lines with similar CJK lengths (couplet/verse)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    line_cjk = [count_cjk_chars(ln) for ln in lines]
    i = 0
    while i < len(lines) - 1:
        a, b = line_cjk[i], line_cjk[i + 1]
        if (
            a in (5, 7)
            and a == b
            and not _QUOTE_BLOCK_RE.search(lines[i])
            and not _QUOTE_BLOCK_RE.search(lines[i + 1])
        ):
            # Advance across the whole verse block
            j = i + 2
            while j < len(lines) and line_cjk[j] == a:
                j += 1
            count += max(1, (j - i) // 2)
            i = j
        else:
            i += 1
    return count


def _tokenize_pos(text: str) -> list[tuple[str, str]]:
    """Lazily import jieba.posseg so module import stays lightweight."""
    import jieba.posseg as pseg

    return [(w.word, w.flag) for w in pseg.cut(text)]


_CLAUSE_PUNCT_DELIM_RE = re.compile(r"[。！？!?…，；,;\n]+")


def _extract_clause_subject_omission_from_tokens(
    tokens: list[tuple[str, str]],
) -> tuple[int, int]:
    """Return (omitted_verb_clauses, total_verb_clauses) reusing chapter POS tokens.

    A clause counts as omitted-subject only when POS tagging finds a verb and NO
    explicit noun/pronoun subject anywhere BEFORE the first verb in that clause.
    Merely lacking a pronoun at the start of a line is NOT counted as omitted.
    """
    omitted = 0
    total = 0
    cur_clause: list[tuple[str, str]] = []

    def _flush(clause_tokens: list[tuple[str, str]]) -> None:
        nonlocal omitted, total
        cjk_len = sum(count_cjk_chars(w) for w, _ in clause_tokens)
        if cjk_len < 2:
            return
        first_verb_idx: int | None = None
        for idx, (word, flag) in enumerate(clause_tokens):
            if count_cjk_chars(word) == 0:
                continue
            if flag.startswith(_VERB_POS_PREFIXES):
                first_verb_idx = idx
                break
        if first_verb_idx is None:
            return
        total += 1
        has_subject = any(
            count_cjk_chars(word) > 0 and flag.startswith(_SUBJECT_POS_PREFIXES)
            for word, flag in clause_tokens[:first_verb_idx]
        )
        if not has_subject:
            omitted += 1

    for word, flag in tokens:
        if _CLAUSE_PUNCT_DELIM_RE.search(word):
            if cur_clause:
                _flush(cur_clause)
                cur_clause = []
        else:
            cur_clause.append((word, flag))
    if cur_clause:
        _flush(cur_clause)
    return omitted, total


def _count_pos_idioms(
    tokens: list[tuple[str, str]],
    matched_cue_words: set[str],
) -> int:
    """Count Jieba POS idiom tags (flag == 'i', >= 4 CJK chars) not already in cue spans."""
    count = 0
    for word, flag in tokens:
        if flag == "i" and count_cjk_chars(word) >= 4 and word not in matched_cue_words:
            count += 1
    return count


def _extract_entities(tokens: list[tuple[str, str]]) -> set[str]:
    """Extract distinct entity/proper-name candidates via POS tags."""
    out: set[str] = set()
    for word, flag in tokens:
        if (
            flag in ("nr", "ns", "nt", "nz", "nrt", "nrfg")
            and count_cjk_chars(word) >= 2
        ):
            out.add(word)
    return out


def _contiguous_windows(rows: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    """Split rows into non-gap-crossing windows of WINDOW_SIZE (step WINDOW_SIZE)."""
    if not rows:
        return []
    ordered = sorted(rows, key=lambda item: item[0])
    runs: list[list[tuple[int, str]]] = [[ordered[0]]]
    for cid, text in ordered[1:]:
        if cid == runs[-1][-1][0] + 1:
            runs[-1].append((cid, text))
        else:
            runs.append([(cid, text)])
    windows: list[list[tuple[int, str]]] = []
    for run in runs:
        for i in range(0, len(run), WINDOW_SIZE):
            windows.append(run[i : i + WINDOW_SIZE])
    return windows


def extract_windows(rows: list[tuple[int, str]]) -> list[dict[str, Any]]:
    """Extract content-free difficulty feature windows from ordered (chapter_id, text).

    No raw source text, snippets, or entity strings are returned.
    """
    windows = _contiguous_windows(rows)
    seen_entities: set[str] = set()
    results: list[dict[str, Any]] = []

    for win in windows:
        first = win[0][0]
        last = win[-1][0]
        chapter_cjk: list[int] = []
        prose_count = 0
        note_count = 0
        total_cjk = 0
        classical_count = 0
        special_count = 0
        sentence_lengths: list[int] = []
        clause_counts: list[int] = []
        window_entities: set[str] = set()
        window_foreign_entities: set[str] = set()
        translit_dot_count = 0
        speaker_turns = 0
        dialogue_titles = 0
        omitted_clauses = 0
        verb_clauses = 0
        source_hashes: list[str] = []

        for _cid, raw_text in win:
            source_hashes.append(sha256(raw_text.encode("utf-8")).hexdigest())
            norm_text, _offsets = _normalize_with_offsets(raw_text)
            if _is_probable_author_note(norm_text):
                note_count += 1
                continue
            cjk = count_cjk_chars(norm_text)
            if cjk == 0:
                continue
            prose_count += 1
            total_cjk += cjk
            chapter_cjk.append(float(cjk))

            c_spans = _count_classical_spans(norm_text)
            matched_cue_words = {norm_text[s:e] for s, e in c_spans}
            classical_count += len(c_spans)
            special_count += _detect_special_structure_count(norm_text, c_spans)
            translit_dot_count += len(_TRANSLIT_DOT_RE.findall(norm_text))

            sentences = _split_sentences(norm_text)
            for sent in sentences:
                sent_cjk = count_cjk_chars(sent)
                sentence_lengths.append(sent_cjk)
                clauses = [
                    c.strip()
                    for c in _CLAUSE_SPLIT_RE.split(sent)
                    if count_cjk_chars(c) > 0
                ]
                clause_counts.append(max(1, len(clauses)))

            quotes = _QUOTE_BLOCK_RE.findall(norm_text)
            speech_hits = len(_SPEECH_CUE_PATTERN.findall(norm_text))
            speaker_turns += max(len(quotes), speech_hits)
            for q in quotes:
                dialogue_titles += len(_DIALOGUE_TITLE_PATTERN.findall(q))

            tokens = _tokenize_pos(norm_text)
            classical_count += _count_pos_idioms(tokens, matched_cue_words)
            window_entities.update(_extract_entities(tokens))
            window_foreign_entities.update(
                word
                for word, flag in tokens
                if flag in _FOREIGN_POS and count_cjk_chars(word) >= 2
            )

            om, tot = _extract_clause_subject_omission_from_tokens(tokens)
            omitted_clauses += om
            verb_clauses += tot

        novel_entities = window_entities - seen_entities
        seen_entities.update(window_entities)

        features: dict[str, float | None] = {
            "classical_cues_per_1k": None,
            "p90_cjk_per_sentence": None,
            "avg_clauses_per_sentence": None,
            "distinct_entities_per_1k": None,
            "novel_entities_per_1k": None,
            "speaker_turns_per_1k": None,
            "dialogue_titles_per_1k": None,
            "median_cjk_per_chapter": None,
            "iqr_over_median": None,
            "omitted_subject_rate": None,
            "special_structure_per_1k": None,
            "transliteration_dots_per_1k": None,
            "foreign_entities_per_1k": None,
        }

        if total_cjk > 0 and prose_count > 0:
            scale = 1000.0 / total_cjk
            features["classical_cues_per_1k"] = classical_count * scale
            features["distinct_entities_per_1k"] = len(window_entities) * scale
            features["novel_entities_per_1k"] = len(novel_entities) * scale
            features["speaker_turns_per_1k"] = speaker_turns * scale
            features["dialogue_titles_per_1k"] = dialogue_titles * scale
            features["special_structure_per_1k"] = special_count * scale
            features["transliteration_dots_per_1k"] = translit_dot_count * scale
            features["foreign_entities_per_1k"] = len(window_foreign_entities) * scale
            features["median_cjk_per_chapter"] = float(median(chapter_cjk))
            features["iqr_over_median"] = _iqr_over_median(chapter_cjk)
            if sentence_lengths:
                features["p90_cjk_per_sentence"] = float(
                    _weighted_percentile([float(x) for x in sentence_lengths], 0.90)
                )
                features["avg_clauses_per_sentence"] = sum(clause_counts) / len(
                    clause_counts
                )
            if verb_clauses > 0:
                features["omitted_subject_rate"] = omitted_clauses / verb_clauses

        missing = [k for k, v in features.items() if v is None]
        results.append(
            {
                "first": first,
                "last": last,
                "chapter_count": len(win),
                "prose_count": prose_count,
                "note_count": note_count,
                "cjk_total": total_cjk,
                "features": features,
                "missing": missing,
                "feature_version": FEATURE_VERSION,
                "lexicon_digest": LEXICON_DIGEST,
                "source_hashes": source_hashes,
            }
        )

    return results
