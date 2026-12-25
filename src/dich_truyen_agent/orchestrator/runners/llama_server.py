from __future__ import annotations

from urllib.parse import urlparse


class LlamaServerError(RuntimeError):
    """Base error for local llama-server operations."""


class LlamaServerUnavailableError(LlamaServerError):
    """Raised when llama-server cannot be reached and autostart is disabled or missing binaries."""


class LlamaServerCrashError(LlamaServerError):
    """Raised when llama-server crashes or times out mid-request."""


def validate_loopback_url(base_url: str) -> str:
    """Ensure base_url strictly targets plain HTTP on loopback without credentials."""
    cleaned = base_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme != "http":
        raise ValueError(
            f"llama-server URL must use http:// scheme, got {parsed.scheme!r}"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("llama-server URL must not include embedded credentials")
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError(
            f"llama-server URL must target loopback (127.0.0.1, localhost, ::1), got {parsed.hostname!r}"
        )
    return cleaned
