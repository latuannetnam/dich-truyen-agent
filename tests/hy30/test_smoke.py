from types import SimpleNamespace

import httpx
import pytest

from tools.hybrid_benchmark.hy30 import smoke
from tools.hybrid_benchmark.hy30.__main__ import parse
from tools.hybrid_benchmark.hy30.driver import dispatch


def test_dispatch_executes_smoke_handler(tmp_path, monkeypatch):
    candidate = tmp_path / "candidate.gguf"
    candidate.touch()
    monkeypatch.setenv("HY30_GGUF", str(candidate))
    run = parse(["run", "--run", "fixture", "--stage", "smoke"])
    observed = []

    def fake_smoke(root, run_id, model):
        observed.append((root, run_id, model))
        return 0, {"status": "pass"}

    monkeypatch.setattr(smoke, "run_smoke", fake_smoke)
    assert dispatch(run, base_dir=tmp_path) == (0, {"status": "pass"})
    assert observed == [(tmp_path / "fixture", "fixture", candidate)]


@pytest.mark.parametrize("fail_count", [False, True])
def test_smoke_loopback_and_cleanup(monkeypatch, fail_count):
    events = []
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "fixture"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2]})
        raise AssertionError(request.url)

    from dich_truyen_agent.orchestrator.runners.llama_server import LlamaServerRunner

    runner = LlamaServerRunner(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(runner, "observed_slot_context", lambda: 8192)
    monkeypatch.setattr(runner, "_ensure_cjk_logit_bias", lambda: {"1": -100.0})
    monkeypatch.setattr(
        runner,
        "_chat_complete",
        lambda *a, **kw: SimpleNamespace(
            content="Tôi mua 3 quyển sách của Lý Minh. [12]",
            prompt_tokens=3 if fail_count else 2,
            completion_tokens=16,
            finish_reason="stop",
            decode_tok_per_s=10,
            truncated=False,
        ),
    )
    monkeypatch.setattr(
        smoke, "start_owned_server", lambda manager: events.append("start")
    )
    monkeypatch.setattr(
        smoke, "stop_owned_server", lambda manager: events.append("stop")
    )
    monkeypatch.setattr(smoke, "gpu_memory", lambda: None)
    monkeypatch.setattr(
        smoke,
        "probe_auxiliary",
        lambda *a: {"note_time": True, "json_patch_shape": True},
    )
    if fail_count:
        with pytest.raises(ValueError, match="prompt count"):
            smoke.probe(object(), runner, "T", 8192)
    else:
        result = smoke.probe(object(), runner, "T", 8192)
        assert result["prompt_tokens"] == 2
        assert "content" not in result
    assert events == ["start", "stop"]
    assert requests[:2] == ["/apply-template", "/tokenize"]
