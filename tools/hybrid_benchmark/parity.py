"""Offline legacy comparison. The child reads only Git archives and synthetic data."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from functools import cache
from hashlib import sha256


ORIGINAL = "3044d0db71904300c8cb62a0b0093c51324cf977"


def _probe():
    def offline(event, args):
        if event in {
            "socket.connect",
            "socket.getaddrinfo",
            "subprocess.Popen",
            "os.system",
            "os.startfile",
        }:
            raise RuntimeError("offline comparison")

    sys.addaudithook(offline)
    sys.path.insert(0, str(Path("source.zip").absolute() / "src"))
    import httpx
    import runpy
    from dich_truyen_agent.orchestrator import hybrid
    from dich_truyen_agent.orchestrator.runners import llama_server as llama

    if "source.zip" not in hybrid.__file__ or "source.zip" not in llama.__file__:
        raise RuntimeError("wrong source")
    fixtures = runpy.run_path("fixtures.py")
    events = []
    pipeline = hybrid.HybridTranslationPipeline
    loop = pipeline.run_translation_loop
    verify = hybrid.verify_chunk_translation

    def verifying(*args, **kwargs):
        result = verify(*args, **kwargs)
        events.append(["decision", str(result)])
        return result

    def observe(self):
        result = loop(self)
        invocations = self.tracer.summary.invocations
        files = sorted((self.workspace_root / "translations").glob("*.txt"))
        events.append(
            [
                "outcome",
                result["status"],
                result.get("error_code"),
                [
                    (i["backend"], i["phase"], i.get("subphase"), i["status"])
                    for i in invocations
                ],
                [sha256(p.read_bytes()).hexdigest() for p in files],
            ]
        )
        return result

    hybrid.verify_chunk_translation = verifying
    pipeline.run_translation_loop = observe
    for name in (
        "circuit_breaker_pauses_after_3_consecutive_crashes",
        "local_single_shot_and_surgical_repair_promotes_without_agy",
        "chunk_escalation_uses_lazy_warm_hydrogen_session",
    ):
        fixtures["test_" + name](Path.cwd() / name)

    def handler(request):
        events.append(
            [
                "request",
                request.method,
                str(request.url),
                sha256(request.content).hexdigest(),
            ]
        )
        if request.url.path == "/props":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "# Chương 1: Mở\n\n"
                            + "Trần Bình An bước đi. " * 40
                        },
                        "finish_reason": "length",
                        "truncated": True,
                    }
                ]
            },
        )

    runner = llama.LlamaServerRunner(
        base_url="http://127.0.0.1:1235", transport=httpx.MockTransport(handler)
    )
    ws = fixtures["_setup_workspace"](
        Path.cwd() / "request", {1: "陈平安" + "行" * 260}
    )
    config = fixtures["OrchestratorConfig"](
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    pipe, _, _ = fixtures["_make_pipeline"](
        ws, config, fixtures["_FakeManager"](), runner
    )
    assert pipe.run_translation_loop()["status"] == "completed"
    assert sum(e[:2] == ["request", "POST"] for e in events) == 1
    assert [e[1] for e in events if e[0] == "outcome"] == [
        "paused",
        "completed",
        "completed",
        "completed",
    ]
    assert any(e[0] == "decision" for e in events)
    print(json.dumps(events, ensure_ascii=True))


@cache
def compare(revision):
    from tools.hybrid_benchmark import evidence as ev
    from tools.hybrid_benchmark.run import _digest

    def git(*args):
        return subprocess.check_output(
            ["git", "--no-replace-objects", *args],
            cwd=ev.ws.PROJECT_ROOT,
            stderr=subprocess.PIPE,
        )

    fixtures = git("show", f"{ev.BASELINE}:tests/test_hybrid_orchestrator.py")
    script = git("show", f"{revision}:tools/hybrid_benchmark/parity.py")
    if script != Path(__file__).read_bytes().replace(b"\r\n", b"\n"):
        raise ValueError("uncommitted parity fixture")
    observations = {}
    for ref in (ORIGINAL, ev.BASELINE, revision):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "probe.py").write_bytes(script)
            (path / "fixtures.py").write_bytes(fixtures)
            (path / "source.zip").write_bytes(
                git("archive", "--format=zip", ref, "src/dich_truyen_agent")
            )
            result = subprocess.check_output(
                [sys.executable, "-I", "-B", "-X", "utf8", "probe.py"],
                cwd=path,
                stderr=subprocess.PIPE,
                timeout=90,
                env={
                    k: v
                    for k, v in os.environ.items()
                    if not k.startswith(("DICH_TRUYEN_", "LLAMA_"))
                },
            )
            observations[ref] = _digest(json.loads(result))
    if len(set(observations.values())) != 1:
        raise ValueError("legacy fixture diverged")
    return _digest(
        [observations, sha256(fixtures).hexdigest(), sha256(script).hexdigest()]
    )


if __name__ == "__main__":
    _probe()
