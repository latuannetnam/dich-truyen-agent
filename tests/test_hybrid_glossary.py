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


def test_rare_names_and_decisions():
    from dich_truyen_agent.orchestrator.hybrid_glossary import (
        rare_name_candidates,
        filter_extra_decisions,
    )

    texts = ["魏檗笑道。崔瀺看着他。欧阳明月先生。司马光说。"]
    terms = {c.term for c in rare_name_candidates(texts, excluded=set())}
    assert terms == {"魏檗", "崔瀺", "欧阳明月", "司马光"}
    assert {
        c.term for c in rare_name_candidates(texts, excluded={"魏檗", "司马光"})
    } == terms - {"魏檗", "司马光"}
    assert (
        len(
            rare_name_candidates(
                ["".join("魏" + chr(i) + "说。" for i in range(0x6500, 0x6530))],
                excluded=set(),
            )
        )
        == 20
    )
    assert filter_extra_decisions(
        terms, {"魏檗", "未知"}, {"魏檗", "司马光", "崔瀺", "其他"}, {"崔瀺"}
    ) == (set(), {"司马光"})


def test_balanced_batch_isolation(tmp_path, monkeypatch):
    from dich_truyen_agent.orchestrator import hybrid_glossary as hg
    import json

    monkeypatch.setattr(hg, "extract_window_glossary_candidates", lambda *a, **k: [])
    ws = tmp_path / "test"
    ws.mkdir()
    atomic_write_yaml(ws / "glossary.yaml", BookGlossary())
    raw = ws / "sample.txt"
    raw.write_text("魏檗笑道。崔瀺看着他。", encoding="utf8")
    sent = []

    class Session:
        def send_turn(self, prompt, **kw):
            batch = json.loads(prompt.split("```json\n")[1].split("\n```")[0])
            assert len(batch) == 1
            sent.append(batch[0]["term"])
            path = Path(prompt.split("output_yaml: ")[1].splitlines()[0])
            path.write_text(
                "accepted: {魏檗: {translation: Test}, 未知: {translation: Test}}\nrejected: [崔瀺, 未知]",
                encoding="utf8",
            )
            return _make_turn_result()

    miner = PreWindowGlossaryMiner(
        workspace_root=ws,
        run_dir=ws / "run",
        model=None,
        session_factory=Session,
        batch_size=1,
        balanced=True,
    )
    stats = miner.mine_window(chapter_ids=[1], raw_paths=[raw])
    assert set(sent) == {"魏檗", "崔瀺"}
    assert stats["extra_batches"] == 2 and stats["extra_accepted"] == 1
    assert not load_rejected_candidates(ws)
    assert set(_load_glossary(workspace_paths(ws.parent, ws.name)).terms) == {"魏檗"}


def test_b2d_synthetic_pair_and_workspace_exclusion(monkeypatch):
    from tools.hybrid_benchmark.run import b2d_pair
    from dich_truyen_agent.orchestrator import hybrid_glossary as hg

    monkeypatch.setattr(hg, "extract_window_glossary_candidates", lambda *a, **k: [])

    def run(book, known):
        return b2d_pair(
            book=book,
            chapter=1,
            texts=["魏檗笑道。崔瀺看着他。"],
            known=known,
            rejected=set(),
            proposals={"魏檗": "A", "崔瀺": "B"},
            gold={"魏檗": "A"},
            batch_size=1,
        )

    control, probe = run("first", {"魏檗"})
    assert control["batches"] == 0 and probe["correct"] == 0
    control, probe = run("second", set())
    assert (
        probe["batches"] == 2 and probe["correct"] == 1 and probe["false_accepts"] == 1
    )
    assert "魏檗" not in str(probe)


def test_split_person_pos_requires_surname(monkeypatch):
    from types import SimpleNamespace
    from dich_truyen_agent.orchestrator import hybrid_glossary as hg

    def cut(text):
        return [
            SimpleNamespace(word=w, flag=f)
            for w, f in zip(text, ["nr", "x", "w", "n", "zg"], strict=True)
        ]

    monkeypatch.setattr(hg, "_name_tokenizer", lambda: SimpleNamespace(cut=cut))
    assert [
        c.term for c in hg.rare_name_candidates(["魏檗。崔瀺"], excluded=set())
    ] == ["魏檗"]


def test_balanced_malformed_decisions(tmp_path):
    from types import SimpleNamespace
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        LlamaServerRunner,
        LocalCompletionResult,
    )

    path = tmp_path / "reply.yaml"
    path.write_text("accepted: {}\nrejected: []\nrejected: [魏檗]", encoding="utf8")
    assert _parse_mining_yaml(path, 1, balanced=True) == ({}, [], True)
    for content, reason in [
        ('{"rejected":["魏檗"]}', "length"),
        ('{"accepted":[],"rejected":["魏檗"]}', "stop"),
        ('{"rejected":[],"rejected":["魏檗"]}', "stop"),
        ('prefix {"rejected":["魏檗"]}', "stop"),
    ]:
        result = LocalCompletionResult(
            content=content, finish_reason=reason, wall_seconds=0.1
        )
        fake = SimpleNamespace(_chat_complete=lambda *a, res=result, **k: res)
        assert LlamaServerRunner.extract_glossary_local(
            fake,
            chapter_id=1,
            candidates=[{"term": "魏檗"}],
            existing_glossary_text="",
            balanced=True,
        ) == ({}, [], result)


def test_exact_exclusions_with_partial_batch_and_separate_stop_lists(
    tmp_path, monkeypatch
):
    import json
    from dich_truyen_agent.orchestrator import hybrid_glossary as hg

    monkeypatch.setattr(
        hg,
        "extract_window_glossary_candidates",
        lambda *a, **kw: [hg.GlossaryCandidate("魏檗笑", 2)],
    )
    for name, stop in (("one", {"魏檗"}), ("two", set())):
        ws = tmp_path / name
        ws.mkdir()
        atomic_write_yaml(
            ws / "glossary.yaml",
            BookGlossary(
                terms={
                    "欧阳明": GlossaryTerm(
                        translation="Locked", source="manual", is_canonical=True
                    )
                }
            ),
        )
        append_rejected_candidates(ws, sorted(stop))
        raw = ws / "sample.txt"
        raw.write_text("欧阳明月说。魏檗笑道。魏檗笑道。欧阳明说。", encoding="utf8")
        batches = []

        class Session:
            def send_turn(self, prompt, **kw):
                batch = json.loads(prompt.split("```json\n")[1].split("\n```")[0])
                batches.append([row["term"] for row in batch])
                path = Path(prompt.split("output_yaml: ")[1].splitlines()[0])
                path.write_text(
                    "accepted: {欧阳明: {translation: Changed}}\nrejected: []",
                    encoding="utf8",
                )
                return _make_turn_result()

        miner = PreWindowGlossaryMiner(
            workspace_root=ws,
            run_dir=ws / "run",
            model=None,
            session_factory=Session,
            batch_size=2,
            balanced=True,
        )
        stats = miner.mine_window(chapter_ids=[1], raw_paths=[raw])
        assert batches[0][0] == "魏檗笑" and len(batches[0]) == 2
        assert {k for batch in batches for k in batch} == {
            "魏檗笑",
            "魏檗",
            "欧阳明月",
        } - stop
        assert stats["extra_batches"] == len(batches) - 1 == int(not stop)
        assert load_rejected_candidates(ws) == stop
        assert (
            _load_glossary(workspace_paths(ws.parent, ws.name))
            .terms["欧阳明"]
            .translation
            == "Locked"
        )


def test_extract_window_glossary_candidates_captures_middle_dot_foreign_names():
    from dich_truyen_agent.orchestrator.hybrid_glossary import (
        extract_window_glossary_candidates,
    )

    cands = extract_window_glossary_candidates(
        ["亚修·希斯推开石门，看向远处的索菲娅·罗兰。"],
        existing_terms=set(),
        rejected_terms=set(),
    )
    terms = {c.term for c in cands}
    assert "亚修·希斯" in terms
    assert "索菲娅·罗兰" in terms
