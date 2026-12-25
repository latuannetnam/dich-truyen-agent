from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from dich_truyen_agent.glossary import _load_glossary
from dich_truyen_agent.models import BookGlossary, GlossaryTerm
from dich_truyen_agent.orchestrator.hybrid_glossary import (
    PreWindowGlossaryMiner,
    _parse_mining_yaml,
    append_rejected_candidates,
    extract_window_glossary_candidates,
    is_chapter_in_mined_window,
    load_mined_windows,
    load_rejected_candidates,
    record_mined_window,
)
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import atomic_write_yaml


def _make_turn_result(
    *,
    exit_code: int = 0,
    timed_out: bool = False,
    cancelled: bool = False,
    context_tokens: int = 5000,
) -> Any:
    now = datetime.now(UTC)
    return type(
        "Res",
        (),
        {
            "exit_code": exit_code,
            "timed_out": timed_out,
            "cancelled": cancelled,
            "started_at": now,
            "ended_at": now,
            "failure_detail": None,
            "data": {
                "status": "SUCCESS" if exit_code == 0 else "ERROR",
                "context_tokens": context_tokens,
                "usage": {},
            },
        },
    )()


def test_extract_candidates_filters_glossary_stoplist_and_caps_snippets(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "book"
    ws.mkdir()
    atomic_write_yaml(
        ws / "glossary.yaml",
        BookGlossary(
            terms={
                "陈平安": GlossaryTerm(
                    translation="Trần Bình An",
                    category="character",
                    source="manual",
                    is_canonical=True,
                )
            }
        ),
    )
    append_rejected_candidates(ws, ["普通词"])

    texts = [
        "陈平安走向青云宗，看见李长生。李长生笑着对李长生说。青云宗很大。普通词普通词。",
        "李长生在青云宗修炼剑诀，遇到了玄铁剑。孤峰出现一次。",
    ]
    cands = extract_window_glossary_candidates(
        texts,
        existing_terms={"陈平安"},
        rejected_terms=load_rejected_candidates(ws),
        snippet_radius=40,
        max_snippets=3,
    )
    surfaces = {c.term for c in cands}
    assert "陈平安" not in surfaces
    assert "普通词" not in surfaces
    assert "青云宗" in surfaces or "玄铁剑" in surfaces
    for c in cands:
        assert len(c.snippets) <= 3


def test_miner_batches_candidates_protects_existing_terms_and_persists_rejected(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "book"
    run_dir = ws / "reports" / "runs" / "r1"
    (ws / "raw").mkdir(parents=True)
    run_dir.mkdir(parents=True)
    atomic_write_yaml(
        ws / "glossary.yaml",
        BookGlossary(
            terms={
                "陈平安": GlossaryTerm(
                    translation="Trần Bình An",
                    category="character",
                    source="manual",
                    is_canonical=True,
                )
            }
        ),
    )
    raw1 = ws / "raw" / "0004-ch4.txt"
    raw1.write_text(
        "陈平安前往青云宗。青云宗山门宏伟。青云宗弟子很多。普通词普通词。",
        encoding="utf-8",
    )

    prompts: list[str] = []

    class _FakeSession:
        def __init__(self) -> None:
            self.closed = False

        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            prompts.append(prompt)
            for line in prompt.splitlines():
                if line.startswith("output_yaml:"):
                    out_p = Path(line.split(":", 1)[1].strip())
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_text(
                        "accepted:\n"
                        "  青云宗:\n"
                        "    translation: Thanh Vân Tông\n"
                        "    category: sect\n"
                        "  陈平安:\n"
                        "    translation: SHOULD_NOT_OVERRIDE\n"
                        "    category: character\n"
                        "rejected:\n"
                        "  - 普通词\n",
                        encoding="utf-8",
                    )
            return _make_turn_result()

        def close(self) -> None:
            self.closed = True

    miner = PreWindowGlossaryMiner(
        workspace_root=ws,
        run_dir=run_dir,
        model="gemini-4-hydrogen-medium",
        session_factory=lambda: _FakeSession(),
        batch_size=150,
    )
    stats = miner.mine_window(chapter_ids=[4], raw_paths=[raw1])
    assert stats["terms_accepted"] == 1
    assert stats["candidates_rejected"] == 1
    assert "普通词" in load_rejected_candidates(ws)

    # Canonical term must remain untouched
    gl = yaml.safe_load((ws / "glossary.yaml").read_text(encoding="utf-8"))
    assert gl["terms"]["陈平安"]["translation"] == "Trần Bình An"
    assert gl["terms"]["青云宗"]["translation"] == "Thanh Vân Tông"

    record_mined_window(run_dir, 4, 10, stats)
    assert any(w["start_ch"] <= 4 <= w["end_ch"] for w in load_mined_windows(run_dir))
    assert is_chapter_in_mined_window(run_dir, 4) is True
    assert is_chapter_in_mined_window(run_dir, 10) is True
    assert is_chapter_in_mined_window(run_dir, 11) is False
    miner.close()


def test_miner_clears_stale_output_yaml_creates_parent_and_invokes_callback(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "book"
    run_dir = ws / "reports" / "runs" / "r1"
    (ws / "raw").mkdir(parents=True)
    run_dir.mkdir(parents=True)
    atomic_write_yaml(ws / "glossary.yaml", BookGlossary(terms={}))

    raw1 = ws / "raw" / "0001-ch1.txt"
    raw1.write_text("青云宗山门宏伟。青云宗弟子众多。", encoding="utf-8")

    # Pre-seed stale staging output that should be removed before send_turn
    stale_out = run_dir / "staging" / "glossary-window-1-1-b0.yaml"
    stale_out.parent.mkdir(parents=True, exist_ok=True)
    stale_out.write_text(
        "accepted:\n"
        "  陈旧词:\n"
        "    translation: Từ Cũ\n"
        "    category: other\n"
        "rejected: []\n",
        encoding="utf-8",
    )

    observed_stale_existed: list[bool] = []
    observed_parent_existed: list[bool] = []
    seen_results: list[Any] = []

    class _FakeSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            observed_parent_existed.append(stale_out.parent.is_dir())
            observed_stale_existed.append(stale_out.exists())
            # Do not write new output so miner must not ingest stale_out
            return _make_turn_result(exit_code=0)

        def close(self) -> None:
            pass

    miner = PreWindowGlossaryMiner(
        workspace_root=ws,
        run_dir=run_dir,
        model="gemini-4-hydrogen-medium",
        session_factory=lambda: _FakeSession(),
        on_turn_result=seen_results.append,
    )
    stats = miner.mine_window(chapter_ids=[1], raw_paths=[raw1])

    assert observed_parent_existed == [True]
    assert observed_stale_existed == [False]
    assert len(seen_results) == 1
    assert stats["terms_accepted"] == 0
    assert stats["warnings"] == 1
    gl = yaml.safe_load((ws / "glossary.yaml").read_text(encoding="utf-8"))
    assert "陈旧词" not in gl["terms"]


def test_miner_creates_staging_parent_when_absent(tmp_path: Path) -> None:
    ws = tmp_path / "book"
    run_dir = ws / "reports" / "runs" / "r1"
    (ws / "raw").mkdir(parents=True)
    run_dir.mkdir(parents=True)
    atomic_write_yaml(ws / "glossary.yaml", BookGlossary(terms={}))

    raw1 = ws / "raw" / "0002-ch2.txt"
    raw1.write_text("玄铁剑锋利无比。玄铁剑寒光闪烁。", encoding="utf-8")

    expected_parent = run_dir / "staging"
    assert not expected_parent.exists()
    parent_existed_in_turn: list[bool] = []

    class _FakeSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            parent_existed_in_turn.append(expected_parent.is_dir())
            out_p = expected_parent / "glossary-window-2-2-b0.yaml"
            out_p.write_text(
                "accepted:\n"
                "  玄铁剑:\n"
                "    translation: Huyền Thiết Kiếm\n"
                "    category: item\n"
                "rejected: []\n",
                encoding="utf-8",
            )
            return _make_turn_result()

        def close(self) -> None:
            pass

    miner = PreWindowGlossaryMiner(
        workspace_root=ws,
        run_dir=run_dir,
        model="gemini-4-hydrogen-medium",
        session_factory=lambda: _FakeSession(),
    )
    stats = miner.mine_window(chapter_ids=[2], raw_paths=[raw1])
    assert parent_existed_in_turn == [True]
    assert stats["terms_accepted"] == 1


def test_miner_invalidates_glossary_cache_after_write(
    tmp_path: Path, monkeypatch: Any
) -> None:
    ws = tmp_path / "book"
    run_dir = ws / "reports" / "runs" / "r1"
    (ws / "raw").mkdir(parents=True)
    run_dir.mkdir(parents=True)
    atomic_write_yaml(
        ws / "glossary.yaml",
        BookGlossary(
            terms={
                "陈平安": GlossaryTerm(
                    translation="Trần Bình An",
                    category="character",
                    source="manual",
                    is_canonical=True,
                )
            }
        ),
    )
    # Prime stat-keyed cache
    paths = workspace_paths(ws.parent, ws.name)
    assert "青云宗" not in _load_glossary(paths).terms

    raw1 = ws / "raw" / "0003-ch3.txt"
    raw1.write_text("青云宗山门宏伟。青云宗弟子众多。", encoding="utf-8")

    clear_calls: list[int] = []
    import dich_truyen_agent.orchestrator.hybrid_glossary as hg

    real_clear = hg.clear_glossary_caches

    def _spy_clear() -> None:
        clear_calls.append(1)
        real_clear()

    monkeypatch.setattr(hg, "clear_glossary_caches", _spy_clear)

    class _FakeSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            out_p = run_dir / "staging" / "glossary-window-3-3-b0.yaml"
            out_p.write_text(
                "accepted:\n"
                "  青云宗:\n"
                "    translation: Thanh Vân Tông\n"
                "    category: sect\n"
                "rejected: []\n",
                encoding="utf-8",
            )
            return _make_turn_result()

        def close(self) -> None:
            pass

    miner = PreWindowGlossaryMiner(
        workspace_root=ws,
        run_dir=run_dir,
        model="gemini-4-hydrogen-medium",
        session_factory=lambda: _FakeSession(),
    )
    stats = miner.mine_window(chapter_ids=[3], raw_paths=[raw1])
    assert stats["terms_accepted"] == 1
    assert clear_calls == [1]
    assert _load_glossary(paths).terms["青云宗"].translation == "Thanh Vân Tông"


def test_parse_mining_yaml_handles_malformed_rejected_types(tmp_path: Path) -> None:
    str_yaml = tmp_path / "str.yaml"
    str_yaml.write_text(
        "accepted:\n"
        "  青云宗:\n"
        "    translation: Thanh Vân Tông\n"
        "    category: sect\n"
        "rejected: 普通词\n",
        encoding="utf-8",
    )
    terms, rejected, had_err = _parse_mining_yaml(str_yaml, 5)
    assert had_err is False
    assert "青云宗" in terms
    assert rejected == []

    int_yaml = tmp_path / "int.yaml"
    int_yaml.write_text("accepted: {}\nrejected: 42\n", encoding="utf-8")
    terms2, rejected2, had_err2 = _parse_mining_yaml(int_yaml, 5)
    assert had_err2 is False
    assert terms2 == {}
    assert rejected2 == []


def test_miner_rotates_session_and_handles_failed_turn_callback(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "book"
    run_dir = ws / "reports" / "runs" / "r1"
    (ws / "raw").mkdir(parents=True)
    run_dir.mkdir(parents=True)
    atomic_write_yaml(ws / "glossary.yaml", BookGlossary(terms={}))

    raw1 = ws / "raw" / "0006-ch6.txt"
    raw1.write_text("青云宗。玄铁剑。", encoding="utf-8")

    created: list[_FakeSession] = []
    seen_results: list[Any] = []
    results = [
        _make_turn_result(exit_code=0, context_tokens=150_000),
        _make_turn_result(exit_code=1, timed_out=False, context_tokens=1000),
    ]

    class _FakeSession:
        def __init__(self) -> None:
            self.closed = False
            created.append(self)

        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            return results.pop(0)

        def close(self) -> None:
            self.closed = True

    miner = PreWindowGlossaryMiner(
        workspace_root=ws,
        run_dir=run_dir,
        model="gemini-4-hydrogen-medium",
        session_factory=lambda: _FakeSession(),
        batch_size=1,
        rotate_context_tokens=120_000,
        on_turn_result=seen_results.append,
    )
    stats = miner.mine_window(chapter_ids=[6], raw_paths=[raw1])
    assert len(created) == 2
    assert created[0] is not created[1]
    assert created[0].closed is True
    assert created[1].closed is True
    assert len(seen_results) == 2
    assert stats["candidates_sent"] == 2
    assert stats["warnings"] == 2


def test_extract_candidates_does_not_glue_verbs_onto_suffix_terms() -> None:
    texts = ["陈平安走向青云宗，遇到了玄铁剑。"]
    cands = extract_window_glossary_candidates(
        texts,
        existing_terms={"陈平安"},
        rejected_terms=set(),
    )
    surfaces = {c.term for c in cands}
    assert "青云宗" in surfaces
    assert "玄铁剑" in surfaces
    assert "安走向青云宗" not in surfaces
    assert "遇到了玄铁剑" not in surfaces
    assert not any("走向" in s or "遇到" in s for s in surfaces)


def test_extract_candidates_counts_proper_suffix_term_once_per_occurrence() -> None:
    texts = ["玄铁剑。玄铁剑。玄铁剑。"]
    cands = extract_window_glossary_candidates(
        texts,
        existing_terms=set(),
        rejected_terms=set(),
    )
    by_term = {c.term: c for c in cands}
    assert "玄铁剑" in by_term
    assert by_term["玄铁剑"].matched_suffix is True
    assert by_term["玄铁剑"].frequency == 3


def test_miner_breaks_immediately_on_reactive_quota_exhaustion(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "book"
    run_dir = ws / "reports" / "runs" / "r1"
    (ws / "raw").mkdir(parents=True)
    run_dir.mkdir(parents=True)
    atomic_write_yaml(ws / "glossary.yaml", BookGlossary(terms={}))

    raw1 = ws / "raw" / "0007-ch7.txt"
    raw1.write_text("青云宗。玄铁剑。李长生。李长生。", encoding="utf-8")

    turns = {"n": 0}

    class _QuotaSession:
        def __init__(self) -> None:
            self.closed = False

        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            turns["n"] += 1
            if turns["n"] == 1:
                for line in prompt.splitlines():
                    if line.startswith("output_yaml:"):
                        out_p = Path(line.split(":", 1)[1].strip())
                        out_p.parent.mkdir(parents=True, exist_ok=True)
                        out_p.write_text(
                            "accepted:\n"
                            "  玄铁剑:\n"
                            "    translation: Huyền Thiết Kiếm\n"
                            "    category: item\n"
                            "rejected: []\n",
                            encoding="utf-8",
                        )
                return _make_turn_result(exit_code=0)
            now = datetime.now(UTC)
            return type(
                "Res",
                (),
                {
                    "exit_code": 1,
                    "timed_out": False,
                    "cancelled": False,
                    "started_at": now,
                    "ended_at": now,
                    "failure_detail": "HTTP 429 RESOURCE_EXHAUSTED quota",
                    "data": {"status": "ERROR"},
                },
            )()

        def close(self) -> None:
            self.closed = True

    miner = PreWindowGlossaryMiner(
        workspace_root=ws,
        run_dir=run_dir,
        model="gemini-4-hydrogen-medium",
        session_factory=lambda: _QuotaSession(),
        batch_size=1,
    )
    stats = miner.mine_window(chapter_ids=[7], raw_paths=[raw1])
    assert turns["n"] == 2
    assert miner.last_quota_error is not None
    assert "429" in miner.last_quota_error
    assert stats["warnings"] == 1
    assert stats["terms_accepted"] == 1
    gl = yaml.safe_load((ws / "glossary.yaml").read_text(encoding="utf-8"))
    assert "玄铁剑" in gl["terms"]
