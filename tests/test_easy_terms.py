from __future__ import annotations

import pytest

from dich_truyen_agent.orchestrator.easy_terms import prepare_terms


@pytest.fixture
def terms_case():
    def _run(*, current: str, future: str):
        sent_payloads: list[dict] = []

        class SpyLocal:
            def extract_glossary_local(self, payload: dict) -> dict:
                sent_payloads.append(payload)
                candidates = payload.get("candidates", [])
                return {
                    "accepted": [
                        {
                            "source": c["term"],
                            "translation": f"VI-{c['term']}",
                            "category": "place",
                        }
                        for c in candidates
                    ],
                    "unresolved": [],
                    "rejected": [],
                }

        def spy_review(payload: dict) -> dict:
            sent_payloads.append({"review": payload})
            return {"status": "ok", "result": {"accepted": [], "rejected": []}}

        overlay = prepare_terms(
            4,
            current,
            [future],
            {},
            local=SpyLocal(),
            review=spy_review,
        )
        blob = str(sent_payloads)
        return {**overlay, "future_text_sent": future in blob}

    return _run


def test_no_future_term(terms_case):
    result = terms_case(current="甲城", future="乙城乙城")
    assert "乙城" not in result["proposed"]
    assert result["future_text_sent"] is False


def test_out_of_batch_ephemeral_reject_failed_overlay_and_canonical_guard():
    from dich_truyen_agent.orchestrator.easy_terms import verified_delta

    class OutOfBatchLocal:
        def extract_glossary_local(self, payload: dict) -> dict:
            return {
                "accepted": [
                    {"source": "甲城", "translation": "Giáp Thành"},
                    {"source": "幽灵城", "translation": "U Linh Thành"},  # out of batch
                    {"source": "甲城", "translation": "Duplicate"},  # duplicate
                ],
                "rejected": ["甲城"],  # already seen as accepted
                "unresolved": [],
            }

    res = prepare_terms(
        4,
        "主角走入甲城，城墙高耸。",
        [],
        {"甲城": {"translation": "OldCanonical", "rejected_aliases": ["BadAlias"]}},
        local=OutOfBatchLocal(),
        review=None,
    )
    # Canonical term already in locked is excluded from mining entirely.
    assert "甲城" not in res["proposed"]
    assert "幽灵城" not in res["proposed"]
    assert res["calls_local"] == 0  # no candidates left after canonical filter

    # Failed local overlay is discarded cleanly.
    class BrokenLocal:
        def extract_glossary_local(self, payload: dict) -> dict:
            raise RuntimeError("boom")

    failed = prepare_terms(
        4,
        "青云宗山门大开。",
        [],
        {},
        local=BrokenLocal(),
        review=None,
    )
    assert failed["status"] == "failed"
    assert failed["proposed"] == {}
    assert verified_delta(failed, "Thanh Vân Tông khai sơn môn.", {}) == {}

    # verified_delta skips terms absent from final text and never overrides canonicals.
    ok_overlay = {
        "status": "ok",
        "proposed": {
            "青云宗": {"source": "青云宗", "translation": "Thanh Vân Tông"},
            "紫霄峰": {"source": "紫霄峰", "translation": "Tử Tiêu Phong"},
            "旧名": {"source": "旧名", "translation": "Mới"},
        },
    }
    locked = {"旧名": {"translation": "Cũ", "rejected_aliases": ["Cấm"]}}
    delta = verified_delta(ok_overlay, "Hắn bước vào Thanh Vân Tông. Mới.", locked)
    assert list(delta) == ["青云宗"]


def test_prepare_terms_supports_llama_server_runner_kwonly_signature():
    from types import SimpleNamespace

    from dich_truyen_agent.models import GlossaryTerm

    seen: list[dict] = []

    class LlamaStyleLocal:
        def extract_glossary_local(
            self,
            *,
            chapter_id: int,
            candidates: list[dict],
            existing_glossary_text: str,
            max_tokens: int = 2048,
            balanced: bool = False,
        ):
            seen.append(
                {
                    "chapter_id": chapter_id,
                    "candidates": candidates,
                    "existing_glossary_text": existing_glossary_text,
                    "balanced": balanced,
                }
            )
            first = candidates[0]["term"]
            terms = {
                first: GlossaryTerm(
                    translation="Thanh Vân Tông",
                    category="sect",
                    source=f"chapter_{chapter_id}_proposal",
                )
            }
            rejected = [c["term"] for c in candidates[1:2]]
            return terms, rejected, SimpleNamespace(content="{}")

    res = prepare_terms(
        4,
        "青云宗山门大开，紫霄峰弟子齐聚。",
        [],
        {"林青": {"translation": "Lâm Thanh", "category": "character"}},
        local=LlamaStyleLocal(),
        review=None,
    )
    assert res["status"] == "ok"
    assert res["calls_local"] == 1
    assert seen and seen[0]["balanced"] is True
    assert "林青" in seen[0]["existing_glossary_text"]
    assert res["proposed"]
    first_src = seen[0]["candidates"][0]["term"]
    assert res["proposed"][first_src]["translation"] == "Thanh Vân Tông"
    assert res["proposed"][first_src]["origin"] == "local_provisional"


def test_sanitize_archaic_pronouns_and_expanded_qa_regex():
    from dich_truyen_agent.models import GlossaryTerm
    from dich_truyen_agent.orchestrator.easy_terms import (
        sanitize_archaic_pronoun_fields,
    )
    from dich_truyen_agent.qa import _find_archaic_modern_pronoun_hits

    terms = {
        "林青": GlossaryTerm(
            translation="Lâm Thanh",
            category="character",
            source="chapter_4_proposal",
            narrator_pronoun="anh ta",
            dialogue_pronouns="tôi/cậu",
        ),
        "长老": {
            "translation": "Trưởng Lão",
            "category": "character",
            "narrator_pronoun": "ông ấy",
            "dialogue_pronouns": "lão phu/tiểu bối",
        },
        "清风": {
            "translation": "Thanh Phong",
            "category": "character",
            "narrator_pronoun": "hắn",
            "dialogue_pronouns": "ta/ngươi",
        },
    }
    cleaned = sanitize_archaic_pronoun_fields(terms, tone="archaic")
    assert cleaned["林青"].narrator_pronoun is None
    assert cleaned["林青"].dialogue_pronouns is None
    assert cleaned["长老"]["narrator_pronoun"] is None
    assert cleaned["长老"]["dialogue_pronouns"] == "lão phu/tiểu bối"
    assert cleaned["清风"]["narrator_pronoun"] == "hắn"

    # Non-archaic tone preserves modern pronouns untouched
    modern = sanitize_archaic_pronoun_fields(terms, tone="modern")
    assert modern["林青"].narrator_pronoun == "anh ta"

    # Expanded qa.py regex catches lowercase mid-sentence tôi & ông ấy / bà ta, excludes tôi luyện
    vi = (
        "# Chương 4: T\n\n"
        "Hắn mỉm cười nói: “Chuyện này tôi tự lo, ông ấy và bà ta không cần bận tâm.”\n"
        "Hắn chăm chỉ tôi luyện đạo tâm, không chịu làm tôi tớ cho ai."
    )
    hits = _find_archaic_modern_pronoun_hits(vi)
    matched_words = {h[1].lower() for h in hits}
    assert "tôi" in matched_words
    assert "ông ấy" in matched_words
    assert "bà ta" in matched_words
    # Line 4 (tôi luyện / tôi tớ) must NOT produce false positives
    assert all(h[0] != 4 for h in hits)
