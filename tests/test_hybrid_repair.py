import json
import pytest
from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
from dich_truyen_agent.orchestrator.hybrid_policy import assess


@pytest.mark.parametrize(
    "entry",
    [
        {"line": True, "text": "x"},
        {"line": 0, "text": "x"},
        {"line": 3, "text": "x"},
        {"line": 1, "text": "x"},
        {"line": 2, "text": "a\n"},
        {"line": 2, "text": "\u2028x"},
        {"line": 2, "text": " "},
        {"line": 2, "text": 3},
        {"line": 2, "text": "a", "extra": 0},
        None,
    ],
)
def test_atomic(entry):
    from dich_truyen_agent.orchestrator.hybrid_repair import validate_patches

    payload = json.dumps({"patches": [{"line": 1, "text": "ok"}, entry]})
    assert validate_patches(payload, {1, 2}, cut=False) is None


def test_limits():
    from dich_truyen_agent.orchestrator.hybrid_repair import validate_patches

    for raw in (
        "",
        "[]",
        "{}",
        '{"patches":[',
        '{"patches":[],"patches":[]}',
        "[" * 2000 + "]" * 2000,
        "9" * 5000,
    ):
        assert validate_patches(raw, {1}, cut=False) is None
    p = '{"patches":[{"line":1,"text":"ok"}]}'
    assert validate_patches(p, set(range(1, 16)), cut=False) == {1: "ok"}
    assert validate_patches(p, set(range(1, 17)), cut=False) is None
    assert validate_patches(p, {1}, cut=True) is None
    assert validate_patches('{"patches":[]}', {1}, cut=False) == {}


def test_edit():
    from dich_truyen_agent.orchestrator.hybrid_repair import accept_edit

    ctx = GlossaryContext(
        chapter_id=1,
        terms={
            "甲": GlossaryContextTerm(
                translation="An", category="character", rejected_aliases=["Bình"]
            )
        },
    )

    def check(text):
        return assess(
            "甲。", text, ctx, chapter_ctx=ctx, tone="archaic", scope="continuation"
        )

    before = check("An 甲.\n乙.\nĐó.")

    def keep(text):
        return accept_edit(before, check(text), {"cjk_residue"})

    assert keep("An đây.\n乙.\nĐó.")
    assert keep("An đây.\nĐây.\nĐó.")
    assert not keep("An 甲.\n乙.\nĐó.")
    assert not keep("An đây.\nĐây.\n甲.")
    assert not keep("An Bình.\nĐây.\nĐó.")
    assert not keep("Đây.\nĐây.\nĐó.")
    assert not keep("An đây.\nĐây.\nĐó")
    assert not keep("An đây.")


def test_repair_scope():
    from dich_truyen_agent.orchestrator.hybrid_repair import repair_targets
    from dich_truyen_agent.orchestrator.hybrid_policy import Finding, QualityDecision

    lines = [str(i) for i in range(1, 17)]

    def select(indices):
        findings = tuple(Finding("cjk_residue", "FAIL", "repair", i) for i in indices)
        return repair_targets(
            QualityDecision("FAIL", findings, "repair", "cjk_residue", {}), lines
        )

    assert len(select([1, *range(1, 16)])) == 15
    assert not select(range(1, 17))
    assert not select([1, None])
    assert select([2]) == [
        dict(line=2, before="1", text="2", after="3", reason="cjk_residue")
    ]


def test_reject_moved_divider():
    from dich_truyen_agent.orchestrator.hybrid_repair import accept_edit

    ctx = GlossaryContext(chapter_id=1)

    def evaluate(text):
        return assess(
            "甲\n***\n乙",
            text,
            ctx,
            chapter_ctx=ctx,
            tone="archaic",
            scope="continuation",
        )

    assert not accept_edit(
        evaluate("Một 甲.\n***\nHai."), evaluate("Một.\nHai.\n***"), {"cjk_residue"}
    )


def test_repair_targets_include_specific_finding_details():
    from dich_truyen_agent.orchestrator.hybrid_repair import repair_targets
    from dich_truyen_agent.orchestrator.hybrid_policy import Finding, QualityDecision

    lines = ["line1", "line2", "line3", "line4"]
    decision = QualityDecision(
        "FAIL",
        (
            Finding("modern_pronoun", "REVIEW", "repair", 2, {"phrase": "cậu ta"}),
            Finding(
                "rejected_alias",
                "FAIL",
                "repair",
                3,
                {"rejected_alias": "Bình", "expected_translation": "An"},
            ),
            Finding("cjk_residue", "FAIL", "repair", 4, {"character": "甲"}),
        ),
        "repair",
        "rejected_alias",
        {},
    )
    targets = repair_targets(decision, lines)
    assert [t["reason"] for t in targets] == [
        "modern_pronoun:cậu ta",
        "rejected_alias:Bình=>An",
        "cjk_residue:甲",
    ]
