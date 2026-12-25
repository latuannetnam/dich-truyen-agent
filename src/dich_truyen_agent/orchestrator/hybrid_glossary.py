from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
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
_PROPER_POS = frozenset({"nr", "ns", "nz", "nt"})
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
        prev_word = ""
        prev_flag = ""
        for pair in pseg.cut(text):
            word = pair.word.strip()
            flag = pair.flag or ""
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


def _parse_mining_yaml(
    yaml_path: Path, chapter_id: int
) -> tuple[dict[str, GlossaryTerm], list[str], bool]:
    if not yaml_path.is_file():
        return {}, [], True
    try:
        loaded = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except Exception:
        return {}, [], True
    if not isinstance(loaded, dict):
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
        rotate_context_tokens: int = 120_000,
        on_turn_result: Callable[[Any], None] | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root)
        self.run_dir = Path(run_dir)
        self.model = model
        self._session_factory = session_factory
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
        paths = workspace_paths(self.workspace_root.parent, self.workspace_root.name)
        glossary = _load_glossary(paths)
        rejected_set = load_rejected_candidates(self.workspace_root)
        texts = [p.read_text(encoding="utf-8") for p in raw_paths if p.is_file()]
        candidates = extract_window_glossary_candidates(
            texts,
            existing_terms=set(glossary.terms.keys()),
            rejected_terms=rejected_set,
        )
        if not candidates:
            return stats

        start_ch, end_ch = min(chapter_ids), max(chapter_ids)
        all_new_terms: dict[str, GlossaryTerm] = {}
        all_rejected: list[str] = []

        for idx in range(0, len(candidates), self.batch_size):
            batch = candidates[idx : idx + self.batch_size]
            stats["candidates_sent"] += len(batch)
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
            session = self._ensure_session()
            res = session.send_turn(prompt, timeout_seconds=timeout_seconds)
            if self._on_turn_result is not None:
                self._on_turn_result(res)
            res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
            ctx = res_data.get("context_tokens")
            if isinstance(ctx, int) and not isinstance(ctx, bool):
                self._last_context_tokens = ctx
            if (
                getattr(res, "timed_out", False)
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
            accepted, rejected, had_err = _parse_mining_yaml(out_yaml, start_ch)
            out_yaml.unlink(missing_ok=True)
            if had_err:
                stats["warnings"] += 1
                continue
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
