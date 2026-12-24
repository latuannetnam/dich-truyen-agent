from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import subprocess
import time
from typing import Any
from urllib.parse import urlparse

import httpx

ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]


def validate_loopback_url(base_url: str) -> str:
    """Validate that base_url strictly targets a local HTTP loopback endpoint."""
    parsed = urlparse(base_url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback endpoint '{base_url}'. "
            "Only http://127.0.0.1, http://localhost, or http://[::1] are permitted."
        )
    return base_url.strip().rstrip("/")


@dataclass
class CompletionResponse:
    """Normalized response from LM Studio /v1/chat/completions."""

    content: str
    wall_seconds: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    decode_tok_per_s: float = 0.0
    stats_source: str = "wall_fallback"
    raw_usage: dict[str, Any] = field(default_factory=dict)


def _extract_decode_speed(
    payload: dict[str, Any], completion_tokens: int, wall_seconds: float
) -> tuple[float, str]:
    stats = payload.get("stats")
    if isinstance(stats, dict):
        tps = stats.get("tokens_per_second")
        if isinstance(tps, (int, float)) and not isinstance(tps, bool) and tps > 0:
            return round(float(tps), 2), "lmstudio_stats"
    timings = payload.get("timings")
    if isinstance(timings, dict):
        tps = timings.get("predicted_per_second")
        if isinstance(tps, (int, float)) and not isinstance(tps, bool) and tps > 0:
            return round(float(tps), 2), "lmstudio_timings"
    if completion_tokens > 0 and wall_seconds > 0:
        return round(completion_tokens / wall_seconds, 2), "wall_fallback"
    return 0.0, "unavailable"


class LMStudioClient:
    """Minimal httpx client restricted strictly to loopback LM Studio endpoints."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:1234",
        *,
        timeout_seconds: float = 600.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = validate_loopback_url(base_url)
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout_seconds,
            transport=transport,
            trust_env=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> LMStudioClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def list_loaded_models(self) -> list[str]:
        """Return identifiers currently served at GET /v1/models."""
        resp = self._client.get("/v1/models")
        resp.raise_for_status()
        data = resp.json()
        items = data.get("data", []) if isinstance(data, dict) else []
        ids: list[str] = []
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                ids.append(item["id"])
        return ids

    def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
        top_p: float = 0.9,
        max_tokens: int = 8192,
        extra_body: dict[str, Any] | None = None,
    ) -> CompletionResponse:
        """Send a single non-streaming chat completion request."""
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if extra_body:
            body.update(extra_body)

        started = time.perf_counter()
        resp = self._client.post("/v1/chat/completions", json=body)
        elapsed = time.perf_counter() - started
        resp.raise_for_status()
        payload = resp.json()

        choices = payload.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise RuntimeError(f"LM Studio returned empty choices for model '{model}'")
        message = choices[0].get("message") or {}
        content = str(message.get("content") or "")

        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        decode_tps, stats_source = _extract_decode_speed(
            payload, completion_tokens, elapsed
        )
        return CompletionResponse(
            content=content,
            wall_seconds=round(elapsed, 3),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            decode_tok_per_s=decode_tps,
            stats_source=stats_source,
            raw_usage=dict(usage),
        )


def _run_lms(
    args: list[str],
    *,
    runner: SubprocessRunner = subprocess.run,
    check: bool = True,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    return runner(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
        timeout=timeout,
    )


def server_is_running(*, runner: SubprocessRunner = subprocess.run) -> bool:
    """Return True when `lms server status` reports an active server."""
    try:
        proc = _run_lms(["lms", "server", "status"], runner=runner, check=False)
    except OSError:
        return False
    combined = f"{proc.stdout}\n{proc.stderr}".lower()
    return proc.returncode == 0 and ("server: on" in combined or "running" in combined)


def list_local_models(*, runner: SubprocessRunner = subprocess.run) -> list[str]:
    """Parse installed model identifiers from `lms ls` output."""
    proc = _run_lms(["lms", "ls"], runner=runner, check=True)
    models: list[str] = []
    skip_prefixes = ("you have ", "llm ", "embedding ", "no models")
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(skip_prefixes) or set(line) <= {"-", "="}:
            continue
        token = line.split()[0]
        if token and token.upper() not in {"LLM", "EMBEDDING", "MODEL"}:
            models.append(token)
    return models


def match_local_model(requested_id: str, installed: list[str]) -> str | None:
    """Match an exact or case-insensitive substring model key against `lms ls`."""
    req_low = requested_id.strip().lower()
    if not req_low:
        return None
    for item in installed:
        if item.lower() == req_low:
            return item
    for item in installed:
        if req_low in item.lower():
            return item
    return None


def unload_all_models(*, runner: SubprocessRunner = subprocess.run) -> None:
    """Unload all models currently resident in LM Studio."""
    _run_lms(["lms", "unload", "--all"], runner=runner, check=False)


def load_model(
    model_id: str,
    *,
    context_length: int,
    gpu_offload: str | float,
    identifier: str,
    timeout: float | None = None,
    runner: SubprocessRunner = subprocess.run,
) -> None:
    """Load a model into LM Studio with explicit context length, offload, and alias."""
    cmd = [
        "lms",
        "load",
        model_id,
        "-c",
        str(context_length),
    ]
    if gpu_offload != "auto":
        cmd.extend(["--gpu", str(gpu_offload)])
    cmd.extend(["--identifier", identifier, "-y"])
    _run_lms(cmd, runner=runner, check=True, timeout=timeout)


def wait_for_model_ready(
    client: LMStudioClient,
    identifier: str,
    *,
    timeout_seconds: float = 180.0,
    poll_interval: float = 2.0,
) -> bool:
    """Poll GET /v1/models until identifier is listed or timeout expires."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() <= deadline:
        try:
            loaded = client.list_loaded_models()
            if identifier in loaded:
                return True
        except httpx.HTTPError:
            pass
        if poll_interval > 0:
            time.sleep(poll_interval)
    return False
