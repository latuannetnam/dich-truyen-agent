import pytest

from tools.hybrid_benchmark.hy30.potential import validate_output_ids, verdict
from tools.hybrid_benchmark.hy30.prompt import build_t_prompt, research_echo
from tools.hybrid_benchmark.hy30.spans import generate_span_with_single_split


@pytest.mark.parametrize(
    ("score", "decision"),
    [
        (6.99, "stop_quality"),
        (7, "limited_potential"),
        (8, "promising"),
        (8.5, "strong_dev_signal"),
    ],
)
def test_verdict_boundaries(score, decision):
    assert (
        verdict(
            valid=True,
            complete=5,
            clean=True,
            score=score,
            gemma=8.5,
            errors=8,
            gemma_errors=8,
        )
        == decision
    )


def test_prompt_ablation_and_echo():
    raw = "甲见乙。"
    glossary = {"甲": "Giáp", "乙": "Ất"}
    texts = [
        build_t_prompt(mode, raw, glossary, {}, "Đuôi riêng")[0][0]["content"]
        for mode in ("R1", "R2", "R3", "R4")
    ]
    assert all("甲 翻译成 Giáp" in t and t.endswith(raw) for t in texts)
    assert ["Đuôi riêng" in t for t in texts] == [False, True, True, True]
    assert ["每对【】" in t for t in texts] == [False, False, True, True]
    assert ["仙侠" in t for t in texts] == [False, False, False, True]
    assert research_echo(raw, "- A → Giáp\n- B → Ất", glossary) == "glossary_echo"
    assert research_echo(raw, "Giáp gặp Ất.", glossary) is None


def test_normal_stop_at_colon_does_not_split():
    raw = "他问："

    def generate(span, tail):
        return dict(
            content="Anh hỏi:",
            finish_reason="stop",
            truncated=False,
            completion_tokens=4,
        )

    result = generate_span_with_single_split(
        raw, (0, len(raw)), generate, source_aware=True
    )
    assert result["status"] == "ok"
    assert len(result["attempts"]) == 1


def test_output_ids_are_identical_before_and_after_json_storage():
    validate_output_ids({670: "hash"}, {670: None})
    validate_output_ids({"670": "hash"}, {670: None})
    with pytest.raises(PermissionError):
        validate_output_ids({673: "hash"}, {670: None})
