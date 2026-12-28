import pytest

from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
from dich_truyen_agent.orchestrator.hybrid_policy import assess
from dich_truyen_agent.text_norm import normalize_cjk_punctuation

HEADER = "# Chương 1\n\n"


@pytest.fixture
def empty_ctx():
    return GlossaryContext(chapter_id=1)


def check(raw, vi, ctx=None, *, scope="continuation", tone="archaic", **kwargs):
    ctx = ctx or GlossaryContext(chapter_id=1)
    return assess(
        raw,
        vi,
        ctx,
        chapter_ctx=kwargs.pop("chapter_ctx", ctx),
        tone=tone,
        scope=scope,
        **kwargs,
    )


def test_missing_both_dividers_fails(empty_ctx):
    q = check("甲\n————\n————\n乙", "Một.\nHai.", empty_ctx)
    assert q.status == "FAIL" and "missing_scene_dividers" in q.codes
    assert q.findings[0].target_line is None
    assert normalize_cjk_punctuation("【A 12】 và 【B】") == "[A 12] và [B]"
    assert check("甲", "【A 12】 và 【B】").status == "PASS"


@pytest.mark.parametrize(
    ("vi", "scope", "code"),
    [
        ("", "continuation", "empty_translation"),
        (HEADER, "chapter", "empty_translation"),
        ("# Chương 2\n\nĐây.", "first", "bad_header"),
        (HEADER + HEADER + "Đây.", "chapter", "duplicate_header"),
        (HEADER + "Đây.", "continuation", "duplicate_header"),
        ("Một.\n***\nHai.", "continuation", "extra_scene_dividers"),
    ],
)
def test_structure(vi, scope, code):
    q = check("甲", vi, scope=scope)
    assert q.status == "FAIL" and code in q.codes


@pytest.mark.parametrize("script", ["字", "한", "あ", "カ", "㐀", "𠀀", "Ａ", "〆"])
def test_residue(script):
    q = check("甲", "Một.\n" + script)
    assert q.status == "FAIL" and q.findings[0].target_line == 2


@pytest.mark.parametrize("text", ["‘Chào.", "”Chào.“", "“‘Chào.”’", "(Chào.", "[Chào."])
def test_ordered_pairs(text):
    assert check("甲。", HEADER + text, scope="chapter").status == "FAIL"


def test_boundary_source_and_apostrophe():
    assert check("甲。", "‘D’Artagnan.’").status == "PASS"
    assert check("“甲", "“Một").status == "REVIEW"
    assert check("“甲乙”", HEADER + "“Một\nhai.”", scope="chapter").status == "PASS"
    assert (
        "source_unbalanced_quotes"
        in check("“甲", HEADER + "Một.", scope="chapter").codes
    )
    assert check("甲。", "Một").status == "REVIEW"
    assert check("甲", "Một").status == "PASS"


@pytest.mark.parametrize("phrase", ["Anh ta", "Cô ấy", "Chúng tôi"])
def test_modern(phrase):
    vi = phrase + " về."
    q = check("甲。", vi)
    assert (
        q.status == "REVIEW" and q.action == "repair" and q.findings[0].target_line == 1
    )
    assert check("甲。", vi, repaired=True).status == "FAIL"
    assert check("甲。", vi, tone="modern").status == "PASS"
    assert check("甲。", "Tôi luyện thép.").status == "PASS"
    assert (
        check(
            "甲。", HEADER.replace("1", "1: " + phrase) + "Một.", scope="first"
        ).status
        == "PASS"
    )


def names(collision=False):
    terms = {
        "魏檗": GlossaryContextTerm(
            translation="Ngụy Bách", category="character", rejected_aliases=["Ngụy Bấn"]
        )
    }
    if collision:
        terms["乙"] = GlossaryContextTerm(translation="Ngụy Bấn", category="character")
    return GlossaryContext(chapter_id=1, terms=terms)


@pytest.mark.parametrize(
    ("n", "hits", "status"), [(1, 0, "REVIEW"), (17, 1, "REVIEW"), (4, 2, "PASS")]
)
def test_unlocked_character(n, hits, status):
    q = check("魏檗。" * n, "Ngụy Bách. " * hits + "Về.", names())
    assert q.status == status
    if status == "REVIEW":
        assert q.findings[0].evidence["n_expected"] == hits
        assert len(q.findings[0].source_spans) == n
        assert q.findings[0].target_line is None


def test_precedence():
    vi = "Anh ta về.\nNgụy Bấn."
    q = check("魏檗。", vi, names())
    assert q.status == "FAIL" and q.reason == "rejected_alias"
    assert check("魏檗。", vi, names(), cut=True).action == "resplit"
    q = check("魏檗。", vi, names(), chapter_ctx=names(True), cut=True)
    assert (
        q.status == "FAIL"
        and q.reason == "glossary_alias_collision"
        and q.action == "block"
    )
    assert q.findings[0].target_line == 2
    q = check("魏檗。", "ngụy bấn.", names(), chapter_ctx=names(True))
    assert q.status == "REVIEW" and q.action == "review"


def test_hard_length_and_observations():
    for length in (299, 1201):
        assert "length_ratio" in check("甲" * 200, "a" * length).codes
    assert "dropped_content" in check("甲" * 1000, "a" * 2199).codes
    raw = "\n".join(["甲" * 125] * 8)
    assert "dropped_content" in check(raw, "a" * 3000).codes
    q = check(raw, "\n".join(["a" * 460] * 6))
    assert q.status == "PASS" and not q.codes
    assert q.observations["low_char_ratio"] and q.observations["low_paragraph_ratio"]


def test_soft_signals_never_authorize_repair():
    for raw, vi, code in [
        ("她来了。", "Hắn đến.", "suspected_gender"),
        ("他来了。", "Nàng đến.", "suspected_gender"),
        ("甲" * 200, "a" * 319 + ".", "low_length_ratio"),
    ]:
        q = check(raw, vi, repaired=True)
        assert q.status == "REVIEW" and q.action == "review" and code in q.codes
    assert check("他与她。", "Hắn và nàng.").status == "PASS"


def test_ambiguous_name_and_header_exclusion():
    ctx = names()
    ctx.terms["乙"] = ctx.terms["魏檗"]
    q = check("魏檗。乙。", "Ngụy Bách.", ctx)
    assert q.status == "REVIEW" and "ambiguous_term" in q.codes
    q = check("魏檗。", "# Chương 1: Ngụy Bách\n\nĐây.", names(), scope="chapter")
    assert q.status == "REVIEW" and q.findings[0].evidence["n_expected"] == 0


def test_fresh_repair_and_line_number():
    q = check("甲。", HEADER + "Một.\nAnh ta về.", scope="chapter")
    assert q.findings[0].target_line == 4
    assert (
        check("甲。", HEADER + "Một.\nHắn về.", scope="chapter", repaired=True).status
        == "PASS"
    )
    assert check("甲。", "Anh ta về. 한", repaired=False).status == "FAIL"


def test_nonfinal_divider_is_not_a_chapter_trailer():
    assert check("甲\n乙\n————", "Một.\nHai.\n————").status == "PASS"


@pytest.mark.parametrize("scope", ["first", "chapter"])
def test_length_ratio_excludes_both_headers(scope):
    raw = "甲" * 200
    q = check(raw, HEADER + "a" * 290, scope=scope)
    assert q.status == "FAIL" and q.reason == "length_ratio"
    assert q.findings[0].evidence["ratio"] == 1.45
    q = check("# 第一章 " + "乙" * 50 + "\n\n" + raw, HEADER + "a" * 360, scope=scope)
    assert q.status == "PASS"
    assert q.observations["char_ratio"] == 1.8
    assert check(raw, HEADER + "a" * 1200, scope=scope).status == "PASS"


def test_reverse_case_collision_never_repairs_exact_rejected_alias():
    chapter = names(True)
    chapter.terms["乙"].translation = "ngụy bấn"
    q = check("魏檗。", "Ngụy Bấn.", names(), chapter_ctx=chapter)
    assert (q.status, q.action) == ("FAIL", "block")
    assert "rejected_alias" not in q.codes
    q = check("魏檗。", "ngụy bấn. 한", names(), chapter_ctx=chapter)
    assert q.status == "FAIL" and q.reason == "cjk_residue"
    assert "folded_alias_collision" in q.codes and "rejected_alias" not in q.codes

    chapter.terms["魏檗"].rejected_aliases.append("Ngụy Ban")
    q = check("魏檗。", "ngụy bấn.\nNgụy Ban.", names(), chapter_ctx=chapter)
    assert q.status == "FAIL" and q.action == "repair"
    assert [f.target_line for f in q.findings if f.code == "rejected_alias"] == [2]


@pytest.mark.parametrize("scope", ["first", "chapter"])
def test_narrative_opening_does_not_hide_loss_or_terms(scope):
    raw = "第一回见他时，魏檗" + "甲" * 200 + "\n乙。"
    q = check(raw, HEADER + "Đây.", names(), scope=scope)
    assert q.status == "FAIL" and q.reason == "length_ratio"
    missing = next(f for f in q.findings if f.code == "glossary_adherence_missing")
    assert missing.source_spans == ((7, 9),)


@pytest.mark.parametrize(
    "heading", ["第一回 见他时", "第1章：见他时", "第一回", "# 第一章见他时"]
)
def test_explicit_or_delimited_heading_is_excluded(heading):
    q = check(heading + "\n" + "甲" * 200, HEADER + "a" * 360, scope="chapter")
    assert q.status == "PASS" and q.observations["char_ratio"] == 1.8


def test_trailing_dividers_before_parenthesized_paratext_are_optional():
    raw = "甲。\n\n————\n\n————\n\n（站点推荐信息）"
    assert check(raw, "Một.", scope="continuation").status == "PASS"
    assert check(raw, HEADER + "Một.", scope="chapter").status == "PASS"
    assert (
        check(raw, "Một.\n\n————\n\n————\n\n(Ghi chú)", scope="continuation").status
        == "PASS"
    )
    extra = check(
        raw, "Một.\n\n————\n\n————\n\n————\n\n(Ghi chú)", scope="continuation"
    )
    assert extra.status == "FAIL" and "extra_scene_dividers" in extra.codes

    mixed = "甲。\n————\n乙。\n————\n（推荐）"
    dropped_all = check(mixed, "Một.\nHai.", scope="continuation")
    assert dropped_all.status == "FAIL"
    assert "missing_scene_dividers" in dropped_all.codes
    assert (
        next(
            f for f in dropped_all.findings if f.code == "missing_scene_dividers"
        ).evidence["expected"]
        == 1
    )
    assert check(mixed, "Một.\n————\nHai.", scope="continuation").status == "PASS"


def test_trailing_paratext_guard_does_not_bypass_prose_or_brackets():
    for raw, vi in [
        ("甲\n————\n————\n乙", "Một.\nHai."),
        ("甲\n————\n（注）正文（注）", "Một.\nHai."),
        ("甲\n————\n【系统提示】", "Một."),
        ("甲\n————\n（“走吧！”）", "Một."),
    ]:
        q = check(raw, vi, scope="continuation")
        assert q.status == "FAIL" and "missing_scene_dividers" in q.codes


def test_chapter_orphan_trailing_divider_matches_canonicalizer():
    raw = "甲。\n\n————\n"
    assert check(raw, HEADER + "Một.\n\n————\n", scope="chapter").status == "PASS"
    dropped = check("甲\n乙\n————", "Một.\nHai.", scope="continuation")
    assert dropped.status == "FAIL" and "missing_scene_dividers" in dropped.codes
