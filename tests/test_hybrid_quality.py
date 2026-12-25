from __future__ import annotations

from pathlib import Path

from dich_truyen_agent.models import (
    BookGlossary,
    BookState,
    ChapterCatalog,
    ChapterCatalogEntry,
    ChapterState,
    GlossaryContext,
    GlossaryContextTerm,
    GlossaryTerm,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.orchestrator.hybrid_quality import (
    _is_term_satisfied,
    check_glossary_adherence,
    clear_adherence_warning,
    load_adherence_warnings,
    normalize_chunk_quotes,
    record_adherence_warning,
    split_chapter_into_semantic_chunks,
    strip_duplicate_continuation_header,
    verify_chunk_translation,
)
from dich_truyen_agent.qa import run_qa_check
from dich_truyen_agent.storage import (
    atomic_write_yaml,
    find_orphan_temp_files,
    sha256_file,
)
from dich_truyen_agent.text_norm import CJK_IDEOGRAPH_RE


def test_chunker_balances_and_protects_open_dialogue_quotes() -> None:
    paras = [
        "甲" * 1800,
        "乙" * 1800 + "“这句话",
        "还在继续说着。”" + "丙" * 1800,
        "丁" * 1800,
        "戊" * 1800,
    ]
    raw = "\n\n".join(paras)
    chunks = split_chapter_into_semantic_chunks(raw, target_cjk=4000)
    assert len(chunks) == 3  # ceil(9000 / 4000) = 3
    for ch in chunks[:-1]:
        assert ch.count("“") == ch.count("”")
    assert "\n\n".join(chunks) == raw


def test_chunker_single_chunk_and_unbalanced_source_fallback() -> None:
    short = "甲" * 1000
    assert split_chapter_into_semantic_chunks(short, target_cjk=4000) == [short]
    assert split_chapter_into_semantic_chunks("", target_cjk=4000) == []

    broken = "\n\n".join(["“" + "甲" * 2500, "乙" * 2500, "丙" * 2500])
    chunks = split_chapter_into_semantic_chunks(broken, target_cjk=4000)
    assert len(chunks) >= 2
    assert sum(len(CJK_IDEOGRAPH_RE.findall(c)) for c in chunks) == 7500


def test_chunker_splits_oversized_single_newline_paragraph() -> None:
    raw = "\n".join(["甲" * 3000, "乙" * 3000, "丙" * 3000])
    chunks = split_chapter_into_semantic_chunks(raw, target_cjk=4000)
    assert len(chunks) == 3
    assert "\n".join(chunks) == raw


def test_strip_duplicate_continuation_header() -> None:
    assert (
        strip_duplicate_continuation_header("# Chương 84: Tiêu Đề\n\nNội dung.")
        == "Nội dung."
    )
    assert (
        strip_duplicate_continuation_header("Nội dung bình thường.")
        == "Nội dung bình thường."
    )


def test_glossary_adherence_gate_filters_and_diacritics() -> None:
    ctx = GlossaryContext(
        chapter_id=4,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
                rejected_aliases=["Trần An"],
            ),
            "山": GlossaryContextTerm(translation="Sơn", category="location"),
            "东西": GlossaryContextTerm(translation="đồ vật", category="other"),
            "剑气": GlossaryContextTerm(
                translation="Kiếm Khí",
                category="cultivation",
                is_canonical=True,
            ),
        },
    )
    res_ok = check_glossary_adherence(
        "陈平安带着山里的东西释放剑气。",
        "trần bình an phóng ra kiếm khí.",
        ctx,
    )
    assert res_ok.ok is True
    assert res_ok.missing_terms == []

    # Accent-sensitive: "Tran Binh An" does NOT satisfy "Trần Bình An"
    res_miss = check_glossary_adherence(
        "陈平安释放剑气。",
        "Tran Binh An dùng sức.",
        ctx,
    )
    assert res_miss.ok is False
    assert [m["term"] for m in res_miss.missing_terms] == ["陈平安", "剑气"]

    # Rejected aliases are forbidden and must NOT satisfy adherence
    res_rejected = check_glossary_adherence(
        "陈平安释放剑气。",
        "Trần An phóng ra kiếm khí.",
        ctx,
    )
    assert res_rejected.ok is False
    assert [m["term"] for m in res_rejected.missing_terms] == ["陈平安"]


def test_verify_chunk_translation_checks_cjk_ratio_quotes_and_adherence() -> None:
    ctx = GlossaryContext(
        chapter_id=4,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
                rejected_aliases=["Trần An"],
            )
        },
    )
    raw = "陈平安" + "走" * 300
    good = "Trần Bình An bước đi " * 40
    assert verify_chunk_translation(raw, good, ctx, is_continuation=True).ok is True

    bad = "“Trần Bình An 走." + "a" * 800
    ver = verify_chunk_translation(raw, bad, ctx, is_continuation=True)
    assert ver.ok is False
    assert ver.cjk_char_count == 1
    assert ver.quote_unbalanced is True
    assert ver.rejected_alias_count == 0
    assert ver.modern_pronoun_hits == 0

    # Rejected alias is a hard failure and records line + reason even with CJK on same line
    bad_alias = "Trần An 走 cùng Trần Bình An.\n" + ("Hắn bước đi rất nhanh. " * 35)
    ver_alias = verify_chunk_translation(raw, bad_alias, ctx, is_continuation=True)
    assert ver_alias.ok is False
    assert ver_alias.rejected_alias_count == 1
    assert "rejected_alias:Trần An" in ver_alias.reasons
    assert len(ver_alias.bad_lines) == 1
    assert ver_alias.bad_lines[0]["line"] == 1
    assert "rejected_alias:Trần An" in ver_alias.bad_lines[0]["reason"]
    assert "cjk_residue:走" in ver_alias.bad_lines[0]["reason"]


def test_verify_chunk_translation_archaic_modern_pronouns() -> None:
    ctx = GlossaryContext(
        chapter_id=4,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
            )
        },
    )
    raw = "陈平安" + "走" * 300
    filler = "Hắn chậm rãi bước qua ngõ nhỏ vắng lặng. " * 20

    # Continuation chunk: line 1 must also be checked (no chapter header on line 1)
    cont_vi = f"Anh ấy nhìn Trần Bình An.\n{filler}"
    assert verify_chunk_translation(raw, cont_vi, ctx, is_continuation=True).ok is True
    assert (
        verify_chunk_translation(
            raw, cont_vi, ctx, is_continuation=True, style_tone="modern-natural"
        ).ok
        is True
    )

    ver_cont = verify_chunk_translation(
        raw, cont_vi, ctx, is_continuation=True, style_tone="archaic"
    )
    assert ver_cont.ok is False
    assert ver_cont.modern_pronoun_hits == 1
    assert ver_cont.length_ratio_ok is True
    assert ver_cont.cjk_char_count == 0
    assert ver_cont.quote_unbalanced is False
    assert ver_cont.rejected_alias_count == 0
    assert ver_cont.missing_terms == []
    assert "modern_pronoun:Anh ấy" in ver_cont.reasons
    assert ver_cont.bad_lines[0]["line"] == 1
    assert "modern_pronoun:Anh ấy" in ver_cont.bad_lines[0]["reason"]

    # Non-continuation chunk: line 1 header is skipped, body line numbers remain 1-based
    first_vi = f"# Chương 4: Tôi đi\n\nCô ấy nhìn Trần Bình An.\n{filler}"
    ver_first = verify_chunk_translation(
        raw, first_vi, ctx, is_continuation=False, style_tone="archaic"
    )
    assert ver_first.ok is False
    assert ver_first.modern_pronoun_hits == 1
    assert "modern_pronoun:Cô ấy" in ver_first.reasons
    assert ver_first.bad_lines[0]["line"] == 3
    assert "modern_pronoun:Cô ấy" in ver_first.bad_lines[0]["reason"]


def test_adherence_warnings_atomic_persistence_and_qa_hook(tmp_path: Path) -> None:
    ws = tmp_path / "book"
    (ws / "raw").mkdir(parents=True)
    (ws / "translations").mkdir(parents=True)
    (ws / "reports").mkdir(parents=True)
    assert load_adherence_warnings(ws) == {}

    raw_file = ws / "raw" / "0001-ch1.txt"
    vi_file = ws / "translations" / "0001-ch1.txt"
    raw_file.write_text("陈平安" + "走" * 120, encoding="utf-8")
    vi_file.write_text("# Chương 1: Mở\n\n" + "Hắn bước đi. " * 25, encoding="utf-8")
    atomic_write_yaml(
        ws / "chapters.yaml",
        ChapterCatalog(
            chapters=[
                ChapterCatalogEntry(
                    chapter_id=1,
                    slug="ch1",
                    source_url="https://example.com/1",
                    original_title="一",
                    raw_filename="0001-ch1.txt",
                    translation_filename="0001-ch1.txt",
                )
            ]
        ),
    )
    atomic_write_yaml(
        ws / "state.yaml",
        BookState(
            chapters=[
                ChapterState(
                    chapter_id=1,
                    raw=StageRecord(
                        status=StageStatus.COMPLETED,
                        canonical_path="raw/0001-ch1.txt",
                        sha256=sha256_file(raw_file),
                    ),
                    translation=StageRecord(
                        status=StageStatus.COMPLETED,
                        canonical_path="translations/0001-ch1.txt",
                        sha256=sha256_file(vi_file),
                    ),
                )
            ]
        ),
    )
    atomic_write_yaml(
        ws / "glossary.yaml",
        BookGlossary(
            terms={
                "陈平安": GlossaryTerm(
                    translation="Trần Bình An",
                    category="character",
                    source="manual",
                )
            }
        ),
    )

    # Empty list is a no-op
    record_adherence_warning(ws, 1, [])
    assert load_adherence_warnings(ws) == {}

    record_adherence_warning(ws, 1, [{"term": "陈平安", "expected": "Trần Bình An"}])
    record_adherence_warning(ws, 2, [{"term": "剑气", "expected": "Kiếm Khí"}])
    assert find_orphan_temp_files(ws) == []
    assert load_adherence_warnings(ws) == {
        1: [{"term": "陈平安", "expected": "Trần Bình An"}],
        2: [{"term": "剑气", "expected": "Kiếm Khí"}],
    }

    report = run_qa_check(ws)
    assert report.summary["error_count"] == 0
    assert any(
        f.severity == "warning" and "adherence" in f.message.lower()
        for f in report.findings
    )


def test_verify_chunk_translation_missing_term_has_snippet_and_no_bogus_bad_line() -> (
    None
):
    ctx = GlossaryContext(
        chapter_id=4,
        terms={
            "飞剑": GlossaryContextTerm(
                translation="Phi Kiếm",
                category="item",
                is_canonical=True,
            )
        },
    )
    raw = "甲" * 100 + "，他突然祭出飞剑斩向远处！" + "乙" * 150
    translated = "# Chương 4: Thử\n\n" + "Hắn chậm rãi tiến lên phía trước. " * 25
    ver = verify_chunk_translation(raw, translated, ctx, is_continuation=False)
    assert ver.ok is False
    assert ver.bad_lines == []
    assert len(ver.missing_terms) == 1
    assert ver.missing_terms[0]["term"] == "飞剑"
    assert ver.missing_terms[0]["expected"] == "Phi Kiếm"
    assert "飞剑" in ver.missing_terms[0]["snippet"]
    assert "glossary_adherence_missing:1" in ver.reasons


def test_clear_adherence_warning_removes_entry_and_unlinks_when_empty(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "book"
    (ws / "reports").mkdir(parents=True)
    # Missing file is a no-op
    clear_adherence_warning(ws, 1)

    record_adherence_warning(ws, 1, [{"term": "陈平安", "expected": "Trần Bình An"}])
    record_adherence_warning(ws, 2, [{"term": "剑气", "expected": "Kiếm Khí"}])
    warn_file = ws / "reports" / "glossary-adherence-warnings.yaml"
    assert warn_file.is_file()

    # Unknown chapter is a no-op
    clear_adherence_warning(ws, 99)
    assert sorted(load_adherence_warnings(ws).keys()) == [1, 2]

    clear_adherence_warning(ws, 1)
    assert load_adherence_warnings(ws) == {
        2: [{"term": "剑气", "expected": "Kiếm Khí"}]
    }
    assert warn_file.is_file()

    clear_adherence_warning(ws, 2)
    assert load_adherence_warnings(ws) == {}
    assert not warn_file.exists()


def test_glossary_adherence_skips_2char_noncanonical_common_words_and_shadowed_substrings() -> (
    None
):
    ctx = GlossaryContext(
        chapter_id=1075,
        terms={
            "辛苦": GlossaryContextTerm(
                translation="Tân Khổ",
                category="cultivation",
                is_canonical=False,
            ),
            "美酒": GlossaryContextTerm(
                translation="Mỹ Tửu",
                category="item",
                is_canonical=False,
            ),
            "电掣": GlossaryContextTerm(
                translation="Điện Xiết",
                category="technique",
                is_canonical=False,
            ),
            "剑气": GlossaryContextTerm(
                translation="Kiếm Khí",
                category="cultivation",
                is_canonical=True,
            ),
            "陈国": GlossaryContextTerm(
                translation="Trần Quốc",
                category="location",
                is_canonical=False,
            ),
            "绣花江": GlossaryContextTerm(
                translation="sông Tú Hoa",
                category="location",
                is_canonical=False,
            ),
            "绣花": GlossaryContextTerm(
                translation="Thêu Hoa",
                category="technique",
                is_canonical=True,
            ),
        },
    )

    # Common 2-char non-canonical words/idioms and shadowed substring must not false-fire
    raw_ok = "他这一路辛苦了，喝点美酒，速度风驰电掣，来到绣花江边。"
    vi_ok = (
        "Hắn cả chặng đường vất vả rồi, uống chút rượu ngon, "
        "tốc độ nhanh như gió chớp, đi tới bên sông Tú Hoa."
    )
    res_ok = check_glossary_adherence(raw_ok, vi_ok, ctx)
    assert res_ok.ok is True
    assert res_ok.missing_terms == []

    # Canonical 2-char term, jieba-tagged 2-char proper noun, and unsatisfied longer compound DO fire
    raw_miss = "他这一路辛苦了，喝点美酒，速度风驰电掣，剑气斩向陈国绣花江。"
    vi_miss = (
        "Hắn cả chặng đường vất vả rồi, uống chút rượu ngon, "
        "tốc độ nhanh như gió chớp, luồng sáng chém về phía bờ sông kia."
    )
    res_miss = check_glossary_adherence(raw_miss, vi_miss, ctx)
    assert res_miss.ok is False
    missing_terms = [m["term"] for m in res_miss.missing_terms]
    assert "剑气" in missing_terms
    assert "陈国" in missing_terms
    assert "绣花江" in missing_terms
    assert "辛苦" not in missing_terms
    assert "美酒" not in missing_terms
    assert "电掣" not in missing_terms


def test_normalize_chunk_quotes_fixes_mixed_and_inverted_even_lines() -> None:
    text = (
        '# Chương 10: "Thử Nghiệm"\r\n'
        "\r\n"
        'Hắn nói: "Đi thôi.” rồi cười: “Đúng vậy." \n'
        "Nàng đáp: ”Hừ“ và ”Được“.\n"
        "Câu lẻ một ngoặc: “Chưa đóng.\n"
        'Câu ba ngoặc: “Một” và "Hai.\n'
    )
    out = normalize_chunk_quotes(text)
    assert out == (
        '# Chương 10: "Thử Nghiệm"\r\n'
        "\r\n"
        "Hắn nói: “Đi thôi.” rồi cười: “Đúng vậy.” \n"
        "Nàng đáp: “Hừ” và “Được”.\n"
        "Câu lẻ một ngoặc: “Chưa đóng.\n"
        'Câu ba ngoặc: “Một” và "Hai.\n'
    )
    assert normalize_chunk_quotes("") == ""


def test_normalize_chunk_quotes_preserves_nested_and_handles_edge_cases() -> None:
    assert (
        normalize_chunk_quotes("“Hắn nói: “Dưới đèn tối thui”, thật vậy.”")
        == "“Hắn nói: ‘Dưới đèn tối thui’, thật vậy.”"
    )
    assert (
        normalize_chunk_quotes("“Chào,” hắn nói, “đi thôi.”")
        == "“Chào,” hắn nói, “đi thôi.”"
    )
    assert normalize_chunk_quotes("”Dưới đèn tối thui“") == "“Dưới đèn tối thui”"
    assert normalize_chunk_quotes('"Ta biết rồi.”') == "“Ta biết rồi.”"


def test_verify_chunk_translation_flags_odd_ascii_quotes_and_caps_quote_bad_lines() -> (
    None
):
    ctx = GlossaryContext(chapter_id=1075, terms={})
    raw = "甲" * 250
    lines = ['Hắn nói: "Mở đầu mà không đóng.'] + [
        f"Dòng lẻ {i}: “Thiếu ngoặc." for i in range(1, 10)
    ]
    filler = "Hắn bước nhanh qua con ngõ dài vắng lặng. " * 15
    vi = "\n".join(lines) + "\n" + filler
    ver = verify_chunk_translation(raw, vi, ctx, is_continuation=True)
    assert ver.ok is False
    assert ver.quote_unbalanced is True
    assert "unbalanced_straight_quotes" in ver.reasons
    assert "unbalanced_curly_quotes" in ver.reasons
    assert len(ver.bad_lines) == 6
    assert [b["line"] for b in ver.bad_lines] == [1, 2, 3, 4, 5, 6]
    assert all(b["reason"] == "unbalanced_quotes" for b in ver.bad_lines)


def test_is_term_satisfied_matches_3word_classifier_stems_only() -> None:
    assert _is_term_satisfied("huyện Hòe Hoàng", "hắn tới thành hòe hoàng.") is True
    assert _is_term_satisfied("Động Phủ cảnh", "đột phá cảnh giới động phủ.") is True
    assert _is_term_satisfied("Lưu Ly Các", "bước vào gác lưu ly.") is True
    assert _is_term_satisfied("Phong Lạc Trấn", "về tới trấn phong lạc.") is True
    assert _is_term_satisfied("Dạ Du Kiếm", "rút thanh kiếm dạ du.") is True
    assert _is_term_satisfied("", "bất kỳ câu nào") is True

    # 2-word terms must NOT be stripped
    assert _is_term_satisfied("Kiếm Khí", "một luồng khí.") is False
    assert _is_term_satisfied("Trần Quốc", "họ trần rời đi.") is False

    # 3-word terms with non-classifier edge words must NOT be stripped
    assert _is_term_satisfied("Trần Bình An", "bình an vô sự.") is False

    # Check masking + missing check integration in check_glossary_adherence
    ctx = GlossaryContext(
        chapter_id=1075,
        terms={
            "槐黄县": GlossaryContextTerm(
                translation="huyện Hòe Hoàng", category="location", is_canonical=True
            ),
            "洞府境": GlossaryContextTerm(
                translation="Động Phủ cảnh", category="cultivation", is_canonical=True
            ),
            "琉璃阁": GlossaryContextTerm(
                translation="Lưu Ly Các", category="location", is_canonical=True
            ),
            "槐黄": GlossaryContextTerm(
                translation="Hòe Hoàng Thành", category="location", is_canonical=True
            ),
            "剑气": GlossaryContextTerm(
                translation="Kiếm Khí", category="cultivation", is_canonical=True
            ),
        },
    )
    res_ok = check_glossary_adherence(
        "他在槐黄县突破洞府境，走进琉璃阁。",
        "Hắn ở thành Hòe Hoàng đột phá cảnh giới Động Phủ, bước vào gác Lưu Ly.",
        ctx,
    )
    assert res_ok.ok is True
    assert res_ok.missing_terms == []

    res_miss = check_glossary_adherence(
        "他催动剑气。",
        "Hắn thúc động một luồng khí.",
        ctx,
    )
    assert res_miss.ok is False
    assert [m["term"] for m in res_miss.missing_terms] == ["剑气"]


def test_normalize_hybrid_chunk0_header_and_verify_header_guard() -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import (
        normalize_hybrid_chunk0_header,
    )

    assert (
        normalize_hybrid_chunk0_header("# Chương 1068: Hỏi Đạo\n\nNội dung.", 1077)
        == "# Chương 1077: Hỏi Đạo\n\nNội dung."
    )
    assert (
        normalize_hybrid_chunk0_header("Chương 1068 - Hỏi Đạo\nNội dung.", 1077)
        == "# Chương 1077: Hỏi Đạo\n\nNội dung."
    )
    assert (
        normalize_hybrid_chunk0_header("# Hỏi Đạo Kiếm Tâm\n\nNội dung.", 1077)
        == "# Chương 1077: Hỏi Đạo Kiếm Tâm\n\nNội dung."
    )
    assert (
        normalize_hybrid_chunk0_header("# Hỏi Đạo Kiếm Tâm\n   \nNội dung.", 1077)
        == "# Chương 1077: Hỏi Đạo Kiếm Tâm\n\nNội dung."
    )
    assert (
        normalize_hybrid_chunk0_header("# Chương 1068 Hỏi Đạo\n\nNội dung.", 1077)
        == "# Chương 1077: Hỏi Đạo\n\nNội dung."
    )
    assert (
        normalize_hybrid_chunk0_header("# Chương 1068\n\nNội dung.", 1077)
        == "# Chương 1077\n\nNội dung."
    )

    ctx = GlossaryContext(chapter_id=1077, terms={})
    raw = "道" * 300
    no_header = "Trần Bình An bước đi rất chậm. " * 25
    ver = verify_chunk_translation(
        raw, no_header, ctx, is_continuation=False, chapter_id=1077
    )
    assert ver.ok is False
    assert ver.header_ok is False
    assert "bad_header" in ver.reasons
    assert ver.bad_lines[0]["line"] == 1

    ver_cont = verify_chunk_translation(
        raw, no_header, ctx, is_continuation=True, chapter_id=1077
    )
    assert ver_cont.header_ok is True


def test_vietnamese_iy_folding_and_canonicalize_glossary_orthography() -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import (
        canonicalize_glossary_orthography,
        fold_vietnamese_iy,
    )

    # Nuclear sole vowel i/y folds identically with tone preserved
    assert fold_vietnamese_iy("Lý Hy Thánh") == fold_vietnamese_iy("Lý Hi Thánh")
    assert fold_vietnamese_iy("Kỳ Lân") == fold_vietnamese_iy("Kì Lân")
    assert fold_vietnamese_iy("Mỹ Nhân") == fold_vietnamese_iy("Mĩ Nhân")
    assert fold_vietnamese_iy("Sỹ Tử") == fold_vietnamese_iy("Sĩ Tử")
    # Off-glides / diphthongs MUST NOT fold
    assert fold_vietnamese_iy("tai") != fold_vietnamese_iy("tay")
    assert fold_vietnamese_iy("mai") != fold_vietnamese_iy("may")
    assert fold_vietnamese_iy("hải") != fold_vietnamese_iy("hãy")
    assert fold_vietnamese_iy("tui") != fold_vietnamese_iy("tuy")

    ctx = GlossaryContext(
        chapter_id=1078,
        terms={
            "李希圣": GlossaryContextTerm(
                translation="Lý Hi Thánh",
                category="character",
                is_canonical=True,
            ),
            "麒麟": GlossaryContextTerm(
                translation="Kì Lân",
                category="other",
            ),
            "士子": GlossaryContextTerm(
                translation="sĩ tử",
                category="other",
            ),
            # Ambiguous pair sharing the same folded key must be skipped
            "奇人A": GlossaryContextTerm(translation="Kì Nhân", category="other"),
            "奇人B": GlossaryContextTerm(translation="Kỳ Nhân", category="other"),
        },
    )
    out = canonicalize_glossary_orthography(
        "Lý Hy Thánh cưỡi Kỳ Lân, gặp Kỳ Nhân và các sỹ tử, còn kỳ lân nhỏ đưa tay lên tai, Sỹ Tử đứng yên.",
        ctx,
    )
    assert "Lý Hi Thánh" in out
    assert "Kì Lân" in out
    assert "các sĩ tử" in out
    assert "kỳ lân nhỏ" in out  # lowercase common words not capitalized
    assert "Sỹ Tử đứng yên" in out  # capitalized form not forced to lowercase
    assert "Kỳ Nhân" in out  # ambiguous key untouched
    assert "đưa tay lên tai" in out


def test_replace_residual_multiword_rejected_aliases() -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import (
        replace_residual_multiword_rejected_aliases,
    )

    ctx = GlossaryContext(
        chapter_id=10,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
                rejected_aliases=["Trần An", "An"],
            )
        },
    )
    fixed, count = replace_residual_multiword_rejected_aliases(
        "Trần An gọi An đi cùng Trần Bình An.", ctx
    )
    assert count == 1
    assert fixed == "Trần Bình An gọi An đi cùng Trần Bình An."


def test_verify_chunk_flags_hangul_and_kana_residue() -> None:
    ctx = GlossaryContext(chapter_id=1077, terms={})
    raw = "星" * 300
    vi = "Vị danh 숙 (túc) và あいう bước đi trong đêm dài. " * 22
    ver = verify_chunk_translation(raw, vi, ctx, is_continuation=True)
    assert ver.ok is False
    assert ver.cjk_char_count >= 4
    assert any("cjk_residue:숙" in bl["reason"] for bl in ver.bad_lines)


def test_normalize_scene_dividers_rewrites_stars_when_raw_uses_emdash() -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import normalize_scene_dividers

    raw = "甲段。\n\n————\n\n乙段。"
    vi = "Đoạn A.\n\n***\n\nĐoạn B.\n\n---\n\nĐoạn C."
    assert (
        normalize_scene_dividers(raw, vi)
        == "Đoạn A.\n\n————\n\nĐoạn B.\n\n————\n\nĐoạn C."
    )
    # Do not rewrite when raw itself uses ***
    raw_stars = "甲段。\n\n***\n\n乙段。"
    assert normalize_scene_dividers(raw_stars, vi) == vi


def test_verify_chunk_dropped_content_gate_and_missing_dividers() -> None:
    ctx = GlossaryContext(chapter_id=85, terms={})
    raw_paras = ["甲" * 120] * 10 + ["————"] + ["乙" * 120] * 2
    raw = "\n\n".join(raw_paras)  # 1,440 CJK, 12 prose paras, 1 divider

    # Summarized short output (< 2.20 chars/CJK) -> dropped_content=True, length_ratio_ok=False
    too_short = "\n\n".join(["Đoạn văn ngắn ngủi tóm tắt."] * 12)
    ver_short = verify_chunk_translation(raw, too_short, ctx, is_continuation=True)
    assert ver_short.ok is False
    assert ver_short.dropped_content is True
    assert ver_short.length_ratio_ok is False
    assert "dropped_content" in ver_short.reasons
    assert ver_short.missing_scene_dividers == 1

    # Merged/dropped paragraphs (< 50% of 12 prose paras = < 6) even with enough chars -> dropped_content=True
    few_paras = "\n\n".join(["Một đoạn rất dài kể lại chuyện xưa. " * 35] * 4)
    ver_paras = verify_chunk_translation(raw, few_paras, ctx, is_continuation=True)
    assert ver_paras.ok is False
    assert ver_paras.dropped_content is True
    assert ver_paras.length_ratio_ok is False
    assert "dropped_content" in ver_paras.reasons

    # Healthy output passes while missing_scene_dividers stays diagnostic-only
    healthy = "\n\n".join(
        ["Trần Bình An chậm rãi bước qua con ngõ nhỏ vắng lặng này. " * 7] * 12
    )
    ver_ok = verify_chunk_translation(raw, healthy, ctx, is_continuation=True)
    assert ver_ok.ok is True
    assert ver_ok.dropped_content is False
    assert ver_ok.missing_scene_dividers == 1
