import unicodedata

import pytest

from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
from dich_truyen_agent.orchestrator.hybrid_terms import (
    alias_collisions,
    count_terms,
    review_alias_collisions,
)


def term(name, *aliases, category="character", canonical=False):
    return GlossaryContextTerm(
        translation=name,
        category=category,
        rejected_aliases=list(aliases),
        is_canonical=canonical,
    )


def context(**terms):
    return GlossaryContext(chapter_id=1, terms=terms)


@pytest.fixture
def wei_ctx():
    return context(魏檗=term("Ngụy Bách", "Ngụy Bấn"))


@pytest.mark.parametrize("correct", [0, 1, 17])
def test_occurrences(correct, wei_ctx):
    vi = "Ngụy Bách. " * correct + "Ngụy Bấn. " * (17 - correct)
    row = count_terms("魏檗。" * 17, vi, wei_ctx)["魏檗"]
    assert (row.n_src, row.n_expected, row.n_rejected) == (17, correct, 17 - correct)
    assert len(row.source_spans) == 17
    assert not row.ambiguous


def test_nested_names_offsets_unicode_and_boundaries():
    ctx = context(崔瀺=term("Thôi Sàm"), 崔瀺儿=term("Thôi Sàm Nhi"))
    vi = unicodedata.normalize("NFD", "THÔI SÀM NHI\nThôi Sàm. XThôi Sàm")
    rows = count_terms("崔瀺儿。崔瀺", vi, ctx)
    assert rows["崔瀺"].source_spans == [(4, 6)]
    assert rows["崔瀺"].target_lines == [2]
    assert rows["崔瀺儿"].n_expected == rows["崔瀺"].n_expected == 1


def test_shared_name_elsewhere_in_chapter():
    ctx = context(崔瀺=term("Lý Nam"), 魏檗=term("Lí Nam"))
    row = count_terms("魏檗", "lí nam", ctx)["魏檗"]
    assert row.ambiguous and row.n_expected == 0


def test_classifier_and_iy():
    ctx = context(
        何黄城=term("Huyện Lý Nam", category="location"), 魏檗=term("Sơn Thanh Nam")
    )
    rows = count_terms("何黄城。魏檗", "Lí Nam, Thanh Nam", ctx)
    assert rows["何黄城"].n_expected == 1
    assert rows["魏檗"].n_expected == 0


def test_alias_inside_longer_name_and_standalone(wei_ctx):
    wei_ctx.terms["崔瀺"] = term("Ngụy Bấn Nhi")
    row = count_terms("魏檗", "Ngụy Bấn Nhi.\nNgụy Bấn.", wei_ctx)["魏檗"]
    assert row.n_rejected == 1
    assert row.target_lines == [2]


def test_collisions_use_full_chapter_and_existing_gate():
    ctx = context(甲=term("Nam An", "Lý Minh"), 乙=term("Lí Minh"))
    collision = [("甲", "乙", "Lý Minh")]
    assert alias_collisions(ctx, "Lý Minh") == collision
    assert alias_collisions(ctx, "lí minh") == []
    assert review_alias_collisions(ctx, "lí minh") == collision
    assert review_alias_collisions(ctx, "xlí minh") == []
    assert not alias_collisions(context(甲=ctx.terms["甲"]), "Lý Minh")


def test_exact_shared_name_is_unassigned_and_alias_is_checked_independently():
    ctx = context(崔瀺=term("Nam An"), 魏檗=term("Nam An", "Ngụy Bấn"))
    rows = count_terms("崔瀺。魏檗", "Nam An. Ngụy Bấn.", ctx)
    assert all(row.ambiguous and row.n_expected == 0 for row in rows.values())
    assert rows["魏檗"].n_rejected == 1


def test_exact_collision_and_unseen_alias():
    ctx = context(崔瀺=term("Nam An", "Liên Hoa"), 魏檗=term("Liên Hoa"))
    assert alias_collisions(ctx, "Liên Hoa") == [("崔瀺", "魏檗", "Liên Hoa")]
    assert alias_collisions(ctx, "Nam An") == []
    assert review_alias_collisions(ctx, "Nam An") == []


def test_alias_collision_with_location_stem_from_another_chunk():
    ctx = context(
        魏檗=term("Ngụy Bách", "Lý Nam"),
        何黄城=term("Huyện Lý Nam", category="location"),
    )
    assert count_terms("何黄城", "Lý Nam", ctx)["何黄城"].ambiguous
    collision = [("魏檗", "何黄城", "Lý Nam")]
    assert alias_collisions(ctx, "Lý Nam") == collision
    assert alias_collisions(ctx, "lí nam") == []
    assert review_alias_collisions(ctx, "lí nam") == collision
