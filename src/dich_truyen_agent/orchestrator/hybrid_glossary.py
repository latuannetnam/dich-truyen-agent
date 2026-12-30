from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
import json
import logging
from pathlib import Path
import re
from typing import Any

import jieba
import jieba.posseg as pseg
import yaml

from dich_truyen_agent.glossary import (
    _load_glossary,
    clear_glossary_caches,
    prepare_glossary_merge,
)
from dich_truyen_agent.models import GlossaryTerm
from dich_truyen_agent.orchestrator.quota import is_quota_exhaustion_error
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import atomic_write_text, atomic_write_yaml

jieba.setLogLevel(logging.WARNING)

REJECTED_CANDIDATES_FILENAME = "glossary-rejected-candidates.yaml"
MINED_WINDOWS_FILENAME = "glossary-windows.json"
_PROPER_POS = frozenset({"nr", "ns", "nz", "nt", "nrt", "nrfg"})
_TRANSLIT_SEPS = frozenset({"·", "・", "•"})
_CJK_SEG_RE = re.compile(r"^[\u4e00-\u9fff]{1,10}$")
_TRANSLIT_TERM_RE = re.compile(
    r"[\u4e00-\u9fff]{1,10}[·・•][\u4e00-\u9fff]{1,10}(?:[·・•][\u4e00-\u9fff]{1,10})*"
)
_DOMAIN_SUFFIXES = frozenset(
    {
        "宗",
        "门",
        "山",
        "城",
        "剑",
        "诀",
        "阁",
        "殿",
        "谷",
        "峰",
        "岛",
        "湖",
        "江",
        "河",
        "教",
        "派",
        "府",
        "郡",
        "州",
        "国",
        "王",
        "祖",
        "尊",
        "真人",
        "长老",
        "丹",
        "阵",
        "印",
        "塔",
        "楼",
        "观",
        "巷",
        "街",
        "桥",
        "镇",
    }
)
_SUFFIX_RE = re.compile(
    r"^[\u4e00-\u9fff]{1,4}(?:"
    + "|".join(sorted(_DOMAIN_SUFFIXES, key=len, reverse=True))
    + r")$"
)
_CJK_ONLY_RE = re.compile(r"^[\u4e00-\u9fff]{2,8}$")
_COMPOUND_PREFIX_RE = re.compile(r"^[\u4e00-\u9fff]{1,4}$")
_COMPOUND_EXCLUDED_FLAG_PREFIXES = frozenset(
    {"v", "r", "p", "u", "c", "d", "w", "m", "q"}
)


@dataclass
class GlossaryCandidate:
    """Deterministic pre-filtered glossary candidate with bounded context snippets."""

    term: str
    frequency: int
    matched_suffix: bool = False
    snippets: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "term": self.term,
            "frequency": self.frequency,
            "matched_suffix": self.matched_suffix,
            "snippets": list(self.snippets),
        }


def load_rejected_candidates(workspace_root: Path) -> set[str]:
    path = Path(workspace_root) / REJECTED_CANDIDATES_FILENAME
    if not path.is_file():
        return set()
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    items = loaded.get("rejected") if isinstance(loaded, dict) else loaded
    if not isinstance(items, list):
        return set()
    return {str(x).strip() for x in items if str(x).strip()}


def append_rejected_candidates(workspace_root: Path, rejected: list[str]) -> None:
    if not rejected:
        return
    existing = load_rejected_candidates(workspace_root)
    merged = sorted(existing | {r.strip() for r in rejected if r and r.strip()})
    path = Path(workspace_root) / REJECTED_CANDIDATES_FILENAME
    atomic_write_text(
        path,
        yaml.safe_dump({"rejected": merged}, allow_unicode=True, sort_keys=False),
    )


def _collect_snippets(
    texts: list[str], term: str, *, radius: int = 40, max_snippets: int = 3
) -> list[str]:
    snippets: list[str] = []
    for txt in texts:
        pos = 0
        while len(snippets) < max_snippets:
            idx = txt.find(term, pos)
            if idx == -1:
                break
            start = max(0, idx - radius)
            end = min(len(txt), idx + len(term) + radius)
            snippet = txt[start:end].replace("\n", " ").strip()
            if snippet not in snippets:
                snippets.append(snippet)
            pos = idx + len(term)
        if len(snippets) >= max_snippets:
            break
    return snippets


# Minimal local surname list from the design §6.3 fixtures.
_SURNAME = re.compile("欧阳|司马|魏|崔")
_CUES = (
    (
        "笑",
        "说",
        "道",
        "问",
        "答",
        "喊",
        "叫",
        "看",
        "望",
        "走",
        "转身",
        "摇头",
        "点头",
        "叹",
        "起身",
        "开口",
        "低声",
        "冷哼",
        "皱眉",
        "拱手",
        "抬手",
    ),
    (
        "先生",
        "公子",
        "姑娘",
        "大人",
        "前辈",
        "师兄",
        "师姐",
        "长老",
        "真人",
        "夫人",
        "老爷",
    ),
)


@cache
def _name_tokenizer():
    return pseg.POSTokenizer(jieba.Tokenizer())


def _split_names(text: str) -> set[int]:
    """Offsets of surname + unknown/rare single character, without dictionary edits."""
    offsets = set()
    pos = 0
    prev = None
    for pair in _name_tokenizer().cut(text):
        if (
            prev
            and prev.flag.startswith("nr")
            and _SURNAME.fullmatch(prev.word)
            and pair.flag in {"x", "zg"}
            and len(pair.word) == 1
        ):
            offsets.add(pos - len(prev.word))
        pos += len(pair.word)
        prev = pair
    return offsets


def rare_name_candidates(
    texts: list[str], *, excluded: set[str], limit: int = 20
) -> list[GlossaryCandidate]:
    evidence: dict[str, set[int]] = {}
    first = {}
    frequency = Counter()
    for index, text in enumerate(texts):
        matches = list(_SURNAME.finditer(text))
        if not matches:
            continue
        split = _split_names(text)
        for match in matches:
            fallback = None
            for size in (1, 2):
                end = match.end() + size
                given = text[match.end() : end]
                if (
                    len(given) != size
                    or not _COMPOUND_PREFIX_RE.fullmatch(given)
                    or any(text.startswith(cues, end - 1) for cues in _CUES)
                ):
                    break
                signals = {
                    i for i, cues in enumerate(_CUES) if text.startswith(cues, end)
                }
                strong = bool(signals)
                if size == 1 and match.start() in split:
                    signals.add(2)
                if signals:
                    fallback = (text[match.start() : end], signals)
                if strong:
                    break
            if fallback:
                term, signals = fallback
                if term in excluded:
                    continue
                first.setdefault(term, (index, match.start()))
                evidence.setdefault(term, set()).update(signals)
    for term in evidence:
        frequency[term] = sum(t.count(term) for t in texts)
    ranked = sorted(
        evidence, key=lambda k: (-len(evidence[k]), -frequency[k], first[k], k)
    )
    return [
        GlossaryCandidate(k, frequency[k], snippets=_collect_snippets(texts, k))
        for k in ranked[: max(0, min(20, limit))]
    ]


def filter_extra_decisions(
    sent: set[str], accepted: set[str], rejected: set[str], single_snippet: set[str]
) -> tuple[set[str], set[str]]:
    return (sent & accepted) - rejected, (sent & rejected) - accepted - single_snippet


def filter_batch(
    batch: list[GlossaryCandidate],
    extras: set[str],
    accepted: dict[str, GlossaryTerm],
    rejected: list[str],
    stats: dict[str, int],
) -> tuple[dict[str, GlossaryTerm], list[str]]:
    sent = {c.term for c in batch}
    weak = {c.term for c in batch if c.term in extras and len(c.snippets) < 2}
    keep, stop = filter_extra_decisions(sent, set(accepted), set(rejected), weak)
    stats["extra_accepted"] = stats.get("extra_accepted", 0) + len(keep & extras)
    stats["extra_rejected"] = stats.get("extra_rejected", 0) + len(stop & extras)
    return {k: v for k, v in accepted.items() if k in keep}, sorted(stop)


def _extract_translit_dot_terms(pairs: list[tuple[str, str]]) -> list[str]:
    """Assemble middle-dot transliterated foreign names bounded by jieba POS tokens."""
    terms: list[str] = []
    n = len(pairs)
    idx = 0
    while idx < n:
        word, _flag = pairs[idx]
        if word not in _TRANSLIT_SEPS:
            if any(sep in word for sep in _TRANSLIT_SEPS):
                terms.extend(_TRANSLIT_TERM_RE.findall(word))
            idx += 1
            continue
        left_parts: list[str] = []
        j = idx - 1
        while (
            j >= 0 and _CJK_SEG_RE.fullmatch(pairs[j][0]) and pairs[j][1] in _PROPER_POS
        ):
            left_parts.append(pairs[j][0])
            j -= 1
        if (
            not left_parts
            and idx - 1 >= 0
            and _CJK_SEG_RE.fullmatch(pairs[idx - 1][0])
            and pairs[idx - 1][1]
            and pairs[idx - 1][1][0] not in _COMPOUND_EXCLUDED_FLAG_PREFIXES
        ):
            left_parts.append(pairs[idx - 1][0])
        if not left_parts:
            idx += 1
            continue
        left_parts.reverse()
        segments = ["".join(left_parts)]
        seps: list[str] = []

        cur = idx
        while cur < n and pairs[cur][0] in _TRANSLIT_SEPS:
            sep_ch = pairs[cur][0]
            k = cur + 1
            right_parts: list[str] = []
            while (
                k < n
                and _CJK_SEG_RE.fullmatch(pairs[k][0])
                and pairs[k][1] in _PROPER_POS
            ):
                right_parts.append(pairs[k][0])
                k += 1
            if (
                not right_parts
                and cur + 1 < n
                and _CJK_SEG_RE.fullmatch(pairs[cur + 1][0])
                and pairs[cur + 1][1]
                and pairs[cur + 1][1][0] not in _COMPOUND_EXCLUDED_FLAG_PREFIXES
            ):
                right_parts.append(pairs[cur + 1][0])
                k = cur + 2
            if not right_parts:
                break
            seps.append(sep_ch)
            segments.append("".join(right_parts))
            cur = k
        if len(segments) >= 2:
            assembled = segments[0]
            for sep_ch, seg in zip(seps, segments[1:]):
                assembled += sep_ch + seg
            terms.append(assembled)
            idx = cur
        else:
            idx += 1
    return terms


def extract_window_glossary_candidates(
    texts: list[str],
    *,
    existing_terms: set[str],
    rejected_terms: set[str],
    snippet_radius: int = 40,
    max_snippets: int = 3,
) -> list[GlossaryCandidate]:
    """Extract proper-noun/suffix CJK candidates unseen in glossary or stop-list."""
    counts: Counter[str] = Counter()
    suffix_hits: set[str] = set()
    excluded = existing_terms | rejected_terms

    for text in texts:
        pairs = [(p.word.strip(), p.flag or "") for p in pseg.cut(text)]
        for t_word in _extract_translit_dot_terms(pairs):
            if t_word not in excluded:
                counts[t_word] += 1
                suffix_hits.add(t_word)
        prev_word = ""
        prev_flag = ""
        for word, flag in pairs:
            if _CJK_ONLY_RE.match(word):
                is_proper = flag in _PROPER_POS
                is_suffix = bool(_SUFFIX_RE.fullmatch(word))
                if (is_proper or is_suffix) and word not in excluded:
                    counts[word] += 1
                    if is_suffix:
                        suffix_hits.add(word)
            if (
                word in _DOMAIN_SUFFIXES
                and prev_word
                and _COMPOUND_PREFIX_RE.fullmatch(prev_word)
                and prev_flag
                and prev_flag[0] not in _COMPOUND_EXCLUDED_FLAG_PREFIXES
            ):
                compound = prev_word + word
                if _CJK_ONLY_RE.match(compound) and compound not in excluded:
                    counts[compound] += 1
                    suffix_hits.add(compound)
            prev_word = word
            prev_flag = flag

    candidates: list[GlossaryCandidate] = []
    for term, freq in counts.items():
        has_suffix = term in suffix_hits
        if freq < 2 and not has_suffix:
            continue
        snippets = _collect_snippets(
            texts, term, radius=snippet_radius, max_snippets=max_snippets
        )
        candidates.append(
            GlossaryCandidate(
                term=term,
                frequency=freq,
                matched_suffix=has_suffix,
                snippets=snippets,
            )
        )
    candidates.sort(key=lambda c: (-int(c.matched_suffix), -c.frequency, c.term))
    return candidates


def extract_current_chapter_candidates(
    current_text: str,
    ahead_texts: list[str],
    *,
    existing_terms: set[str],
    rejected_terms: set[str],
    lookahead_cap: int = 10,
    batch_cap: int = 150,
    snippet_radius: int = 40,
    max_snippets: int = 3,
) -> list[GlossaryCandidate]:
    """Count candidates across current + <=lookahead_cap chapters, returning ONLY current hits.

    Snippets are collected strictly from ``current_text`` so future prose never leaves CPU.
    """
    if not current_text or not current_text.strip():
        return []
    bounded_ahead = list(ahead_texts[: max(0, int(lookahead_cap))])
    current_cands = extract_window_glossary_candidates(
        [current_text],
        existing_terms=existing_terms,
        rejected_terms=rejected_terms,
        snippet_radius=snippet_radius,
        max_snippets=max_snippets,
    )
    rare_current = rare_name_candidates(
        [current_text], excluded=existing_terms | rejected_terms, limit=20
    )
    by_term: dict[str, GlossaryCandidate] = {c.term: c for c in current_cands}
    for rc in rare_current:
        by_term.setdefault(rc.term, rc)
    if not by_term:
        return []
    for term, cand in by_term.items():
        if term not in current_text:
            continue
        cand.frequency += sum(txt.count(term) for txt in bounded_ahead)
    filtered = [c for c in by_term.values() if c.term in current_text]
    filtered.sort(key=lambda c: (-c.frequency, not c.matched_suffix, c.term))
    return filtered[: max(0, int(batch_cap))]


def load_mined_windows(run_dir: Path) -> list[dict[str, Any]]:
    path = Path(run_dir) / MINED_WINDOWS_FILENAME
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return list(data) if isinstance(data, list) else []
    except Exception:
        return []


def is_chapter_in_mined_window(run_dir: Path, chapter_id: int) -> bool:
    return any(
        int(w.get("start_ch", 0)) <= chapter_id <= int(w.get("end_ch", -1))
        for w in load_mined_windows(run_dir)
    )


def record_mined_window(
    run_dir: Path, start_ch: int, end_ch: int, stats: dict[str, int]
) -> None:
    windows = load_mined_windows(run_dir)
    windows.append({"start_ch": start_ch, "end_ch": end_ch, **stats})
    path = Path(run_dir) / MINED_WINDOWS_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(windows, ensure_ascii=False, indent=2))


def unique_mapping(pairs):
    data = {}
    for key, value in pairs:
        if not isinstance(key, str) or not key.strip() or key.strip() in data:
            raise ValueError("invalid or duplicate mining key")
        data[key.strip()] = value
    return data


class _MiningLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        return unique_mapping(self.construct_pairs(node, deep=deep))


def valid_mining_payload(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    accepted = data.get("accepted", {})
    rejected = data.get("rejected", [])
    return (
        isinstance(accepted, dict)
        and isinstance(rejected, list)
        and all(isinstance(x, str) and x.strip() for x in rejected)
        and all(
            isinstance(key, str)
            and key.strip()
            and isinstance(value, dict)
            and isinstance(value.get("translation"), str)
            and value["translation"].strip()
            and all(
                value.get(field) is None or isinstance(value[field], str)
                for field in (
                    "category",
                    "note",
                    "narrator_pronoun",
                    "dialogue_pronouns",
                )
            )
            for key, value in accepted.items()
        )
    )


def _parse_mining_yaml(
    yaml_path: Path, chapter_id: int, *, balanced: bool = False
) -> tuple[dict[str, GlossaryTerm], list[str], bool]:
    if not yaml_path.is_file():
        return {}, [], True
    try:
        loaded = yaml.load(
            yaml_path.read_text(encoding="utf-8"),
            Loader=_MiningLoader if balanced else yaml.SafeLoader,
        )
    except Exception:
        return {}, [], True
    if not isinstance(loaded, dict) or (balanced and not valid_mining_payload(loaded)):
        return {}, [], True
    accepted_raw = loaded.get("accepted") or {}
    terms: dict[str, GlossaryTerm] = {}
    if isinstance(accepted_raw, dict):
        for term, entry in accepted_raw.items():
            if (
                not isinstance(term, str)
                or not term.strip()
                or not isinstance(entry, dict)
            ):
                continue
            trans = entry.get("translation")
            if not isinstance(trans, str) or not trans.strip():
                continue
            terms[term.strip()] = GlossaryTerm(
                translation=trans.strip(),
                category=str(entry.get("category") or "other"),
                source=f"chapter_{chapter_id}_proposal",
                is_canonical=False,
                note=entry.get("note") if isinstance(entry.get("note"), str) else None,
                narrator_pronoun=(
                    entry.get("narrator_pronoun")
                    if isinstance(entry.get("narrator_pronoun"), str)
                    else None
                ),
                dialogue_pronouns=(
                    entry.get("dialogue_pronouns")
                    if isinstance(entry.get("dialogue_pronouns"), str)
                    else None
                ),
            )
    rejected_raw = loaded.get("rejected")
    if not isinstance(rejected_raw, list):
        rejected_raw = []
    rejected = [
        str(x).strip() for x in rejected_raw if isinstance(x, str) and x.strip()
    ]
    return terms, rejected, False


class PreWindowGlossaryMiner:
    """Warm-session agy glossary miner operating on pre-filtered candidate snippets."""

    def __init__(
        self,
        *,
        workspace_root: Path,
        run_dir: Path,
        model: str | None,
        session_factory: Callable[[], Any],
        batch_size: int = 150,
        balanced: bool = False,
        rotate_context_tokens: int = 120_000,
        on_turn_result: Callable[[Any], None] | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root)
        self.run_dir = Path(run_dir)
        self.model = model
        self._session_factory = session_factory
        self.balanced = balanced
        self.batch_size = max(1, batch_size)
        self.rotate_context_tokens = rotate_context_tokens
        self._on_turn_result = on_turn_result
        self._session: Any = None
        self._last_context_tokens = 0
        self.last_quota_error: str | None = None

    def _ensure_session(self) -> Any:
        if (
            self._session is not None
            and self._last_context_tokens >= self.rotate_context_tokens
        ):
            self.close()
        if self._session is None:
            self._session = self._session_factory()
            self._last_context_tokens = 0
        return self._session

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            except Exception:
                pass
            self._session = None
            self._last_context_tokens = 0

    def mine_window(
        self,
        *,
        chapter_ids: list[int],
        raw_paths: list[Path],
        timeout_seconds: float = 600.0,
    ) -> dict[str, int]:
        stats = {
            "candidates_sent": 0,
            "terms_accepted": 0,
            "candidates_rejected": 0,
            "warnings": 0,
        }
        self.last_quota_error = None
        if not chapter_ids or not raw_paths:
            return stats
        from dich_truyen_agent.glossary import (
            _load_cjk_book_title,
            _strip_leading_book_title_header,
        )

        paths = workspace_paths(self.workspace_root.parent, self.workspace_root.name)
        glossary = _load_glossary(paths)
        rejected_set = load_rejected_candidates(self.workspace_root)
        cjk_book_title = _load_cjk_book_title(self.workspace_root)
        excluded_existing = set(glossary.terms.keys()) | (
            {cjk_book_title} if cjk_book_title else set()
        )
        texts = [
            _strip_leading_book_title_header(
                p.read_text(encoding="utf-8"), cjk_book_title
            )
            for p in raw_paths
            if p.is_file()
        ]
        candidates = extract_window_glossary_candidates(
            texts,
            existing_terms=excluded_existing,
            rejected_terms=rejected_set,
        )
        base_count = len(candidates)
        extras = set()
        if self.balanced:
            extra = rare_name_candidates(
                texts,
                excluded=excluded_existing
                | rejected_set
                | {c.term for c in candidates},
            )
            extras = {c.term for c in extra}
            candidates.extend(extra)
            stats.update(
                extra_batches=0, extra_sent=0, extra_accepted=0, extra_rejected=0
            )
        if not candidates:
            return stats

        start_ch, end_ch = min(chapter_ids), max(chapter_ids)
        all_new_terms: dict[str, GlossaryTerm] = {}
        all_rejected: list[str] = []

        for idx in range(0, len(candidates), self.batch_size):
            batch = candidates[idx : idx + self.batch_size]
            stats["candidates_sent"] += len(batch)
            if self.balanced:
                stats["extra_batches"] += int(idx >= base_count)
                stats["extra_sent"] += sum(c.term in extras for c in batch)
            out_yaml = (
                self.run_dir
                / "staging"
                / f"glossary-window-{start_ch}-{end_ch}-b{idx // self.batch_size}.yaml"
            )
            out_yaml.parent.mkdir(parents=True, exist_ok=True)
            out_yaml.unlink(missing_ok=True)
            payload_json = json.dumps(
                [c.to_dict() for c in batch], ensure_ascii=False, indent=2
            )
            prompt = (
                "[GLOSSARY MINING — CANDIDATE CONFIRMATION ONLY]\n"
                "Xác nhận candidate nào là tên riêng/thuật ngữ tiểu thuyết MỚI, đặt tên Hán-Việt "
                "và gán `narrator_pronoun` (bắt buộc cho `character`). "
                "KHÔNG sửa term cũ đã có. Ghi kết quả YAML (2 khóa: `accepted`, `rejected`) vào:\n"
                f"output_yaml: {out_yaml.resolve()}\n\n"
                f"Candidates:\n```json\n{payload_json}\n```\n"
            )
            if self.balanced:
                prompt += "Chỉ trả về khóa trong batch này. Nếu không chắc, bỏ qua ở cả hai danh sách."
            session = self._ensure_session()
            res = session.send_turn(prompt, timeout_seconds=timeout_seconds)
            if self._on_turn_result is not None:
                self._on_turn_result(res)
            res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
            ctx = res_data.get("context_tokens")
            if isinstance(ctx, int) and not isinstance(ctx, bool):
                self._last_context_tokens = ctx
            if (
                (self.balanced and res_data.get("status") == "ERROR")
                or getattr(res, "timed_out", False)
                or getattr(res, "cancelled", False)
                or getattr(res, "exit_code", 0) not in (None, 0)
            ):
                stats["warnings"] += 1
                self.close()
                err_parts = [
                    str(part).strip()
                    for part in (
                        getattr(res, "failure_detail", None),
                        res_data.get("error"),
                    )
                    if part is not None and str(part).strip()
                ]
                err_detail = "\n".join(err_parts)
                if is_quota_exhaustion_error(err_detail):
                    self.last_quota_error = err_detail
                    break
                continue
            accepted, rejected, had_err = _parse_mining_yaml(
                out_yaml, start_ch, balanced=self.balanced
            )
            out_yaml.unlink(missing_ok=True)
            if had_err:
                stats["warnings"] += 1
                continue
            if self.balanced:
                accepted, rejected = filter_batch(
                    batch, extras, accepted, rejected, stats
                )
            # Strictly keep only terms absent from existing canonical glossary
            for term, gterm in accepted.items():
                if term not in glossary.terms:
                    all_new_terms[term] = gterm
            all_rejected.extend(rejected)

        if all_new_terms:
            merged, _ = prepare_glossary_merge(
                self.workspace_root, start_ch, all_new_terms
            )
            atomic_write_yaml(paths.glossary, merged)
            clear_glossary_caches()
            stats["terms_accepted"] = len(all_new_terms)
        if all_rejected:
            append_rejected_candidates(self.workspace_root, all_rejected)
            stats["candidates_rejected"] = len(set(all_rejected))
        return stats
