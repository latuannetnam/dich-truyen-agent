from __future__ import annotations

from hashlib import sha256
import json

import pytest

from dich_truyen_agent.orchestrator.difficulty_features import (
    FEATURE_VERSION,
    GROUP_ORDER,
    LEXICON_DIGEST,
    allowed_ids,
    extract_windows,
    read_allowed_chapters,
)


def test_no_window_crosses_a_gap():
    assert allowed_ids([1, 2, 3, 4, 5], {3}) == [[1, 2], [4, 5]]


def test_read_allowed_blocks_excluded_and_deduplicates_hashes():
    called: list[int] = []
    texts = {
        1: "张三走进山门，心中有些紧张。",
        2: "张三走进山门，心中有些紧张。",  # duplicate content hash
        4: "李四在山脚看着远方。",
    }

    def reader(cid: int) -> tuple[str, str]:
        if cid == 3:
            raise AssertionError("forbidden chapter 3 must never be read")
        called.append(cid)
        text = texts[cid]
        return text, sha256(text.encode("utf-8")).hexdigest()

    rows, dups = read_allowed_chapters([1, 2, 3, 4], {3}, reader)
    assert called == [1, 2, 4]
    assert dups == 1
    assert [cid for cid, _ in rows] == [1, 4]


def test_read_allowed_rejects_hash_mismatch():
    def bad_reader(cid: int) -> tuple[str, str]:
        return "正文内容", "0" * 64

    with pytest.raises(ValueError, match="hash mismatch"):
        read_allowed_chapters([1], set(), bad_reader)


def test_extract_windows_respects_prefix_gap_and_hides_raw_text():
    rows = [(i, "陈平安抬头看向远处，说道：“今日山风甚大。”") for i in range(1, 26)]
    rows.append((30, "陈平安又转身下山。"))
    windows = extract_windows(rows)
    assert [(w["first"], w["last"]) for w in windows] == [
        (1, 20),
        (21, 25),
        (30, 30),
    ]
    assert windows[0]["prose_count"] == 20
    assert windows[0]["feature_version"] == FEATURE_VERSION
    assert windows[0]["lexicon_digest"] == LEXICON_DIGEST
    dumped = json.dumps(windows, ensure_ascii=False)
    assert "陈平安" not in dumped
    assert "山风甚大" not in dumped
    assert GROUP_ORDER == (
        "classical",
        "sentence_structure",
        "entities",
        "dialogue",
        "length",
        "subject_omission",
        "special_structure",
    )


def test_sentence_split_keeps_closing_quote_and_novel_entities_causal():
    ch1 = "“师兄，我们走吧。”林青说道。“好。”"
    ch2 = "“师兄，我们走吧。”林青说道。“王五也来了。”"
    windows = extract_windows([(1, ch1), (2, ch2)])
    assert len(windows) == 1
    assert windows[0]["features"]["p90_cjk_per_sentence"] is not None
    # Split across gap so window 2 sees window 1 entities only in past.
    split_windows = extract_windows([(1, ch1), (25, ch1)])
    assert split_windows[0]["features"]["novel_entities_per_1k"] is not None
    # Second window repeats exact same entities -> novel count must be 0.
    assert split_windows[1]["features"]["novel_entities_per_1k"] == 0.0


def test_empty_and_ambiguous_short_prose():
    windows = extract_windows([(1, "   \n\t  ")])
    assert len(windows) == 1
    assert windows[0]["prose_count"] == 0
    assert "classical_cues_per_1k" in windows[0]["missing"]
    assert windows[0]["features"]["classical_cues_per_1k"] is None

    # Short narrative without clear notice markers stays prose.
    ambig = extract_windows([(1, "山门开了。")])
    assert ambig[0]["prose_count"] == 1
    assert ambig[0]["note_count"] == 0

    # Clear pure author notice is separated from prose stats.
    note = extract_windows(
        [(1, "请假条\n各位书友，今天身体不适停更一天，明天恢复更新，感谢月票。")]
    )
    assert note[0]["prose_count"] == 0
    assert note[0]["note_count"] == 1


def test_subject_omission_not_equated_with_missing_line_start_pronoun():
    # Line starts with an adverb/time word before an explicit noun subject ("陈平安").
    with_subject = extract_windows([(1, "清晨时分陈平安推门出去。")])
    assert with_subject[0]["features"]["omitted_subject_rate"] == 0.0

    # Clause starting directly with a verb without subject counts as omitted.
    without_subject = extract_windows([(1, "转身推开木门。")])
    assert without_subject[0]["features"]["omitted_subject_rate"] is not None
    assert without_subject[0]["features"]["omitted_subject_rate"] > 0.0


def test_v2130_extracts_transliteration_dots_and_foreign_entities():
    assert FEATURE_VERSION == "v2130-features-v1"
    ch = (
        "亚修·希斯走进学院大门，看见伊芙琳·克莱尔和奥古斯都·冯·贝尔正在交谈。"
        "亚修·希斯点头示意。"
    )
    windows = extract_windows([(1, ch)])
    feats = windows[0]["features"]
    assert feats["transliteration_dots_per_1k"] is not None
    assert feats["transliteration_dots_per_1k"] > 0.0
    assert feats["foreign_entities_per_1k"] is not None
    # Content-free contract preserved
    assert "亚修" not in json.dumps(windows, ensure_ascii=False)


def test_expanded_author_note_patterns_are_detected():
    for sample in (
        "聊聊近况\n各位书友今天卡文整理大纲，补更安排明天说一下，谢谢。",
        "完结感言\n月初和月底都感谢大家，推本新书，欠更已补完。",
    ):
        windows = extract_windows([(1, sample)])
        assert windows[0]["note_count"] == 1
        assert windows[0]["prose_count"] == 0
