import json
from types import SimpleNamespace
from dich_truyen_agent.orchestrator.hybrid_budget import (
    budget,
    is_cut,
    patch_budget,
    prompt_tokens,
)
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LocalCompletionResult,
    _estimate_prompt_tokens,
)


def test_budget_and_cut():
    b = budget(16384, 12000, 3000, 3600)
    assert (b.max_tokens, b.reserve, b.fits) == (3872, 4928, False)
    assert budget(16384, 14500, 1500, 1800).max_tokens == 1372
    assert budget(1024, 0, 0, 0).fits
    assert budget(32768, 0, 0, 641).reserve == 641
    assert budget(32768, 0, 0, 0).max_tokens == 12288
    assert not is_cut(SimpleNamespace(completion_tokens=12))
    for reason, flag, n, expected in [
        ("length", None, 1, True),
        ("stop", True, 1, True),
        ("stop", False, 10, False),
        (None, None, 10, True),
        (None, None, 9, False),
    ]:
        assert (
            is_cut(
                LocalCompletionResult(
                    "ok",
                    0.1,
                    completion_tokens=n,
                    finish_reason=reason,
                    truncated=flag,
                    requested_max_tokens=10,
                )
            )
            is expected
        )


def test_estimates():
    assert (
        prompt_tokens([{"content": "a"}, {"content": "b"}])
        == (11 * _estimate_prompt_tokens("a\nb") + 9) // 10
    )
    patches = [{"line": 1, "text": '"Dòng"'}]
    b = patch_budget(16384, 200, patches)
    assert b.reserve == _estimate_prompt_tokens(
        json.dumps({"patches": patches}, ensure_ascii=False)
    )
    assert b.max_tokens == 2048
    assert not patch_budget(16384, 200, [{"line": 1, "text": "x" * 7000}]).fits
