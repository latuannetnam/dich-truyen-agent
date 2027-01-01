"""Explicit model/draft selection, verification, loopback manager, and prompt counting."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any

import httpx

from dich_truyen_agent.orchestrator.easy_prompt import EASY_SAMPLING
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerManager,
    LlamaServerRunner,
    inspect_gguf_capabilities,
    load_cjk_logit_bias,
    validate_loopback_url,
)

T_EXPECTED_SIZE = 19_502_694_048
T_EXPECTED_SHA256 = "6e301af0e6d374ff16953dd61665c53e2993ef0b439e2d5ee28f1b6f6570bfea"
T_EXPECTED_ARCH = "hy_v3"


def options(branch: str, model: str | Path, draft: str | Path | None) -> dict[str, Any]:
    """Return explicit G/T model options that never inherit .env MTP or LoRA."""
    if not model or branch not in {"G", "T"} or (branch == "G") != bool(draft):
        raise ValueError("invalid model or draft")
    return {
        "llama_model": str(model),
        "llama_mtp_model": str(draft) if draft else None,
        "llama_mtp_disabled": branch == "T",
        "llama_mtp_model_explicit": True,
        "llama_lora": None,
        "llama_lora_disabled": True,
    }


def sampler(branch: str) -> dict[str, Any]:
    """Return locked sampling parameters for branch G or T."""
    if branch == "G":
        return dict(EASY_SAMPLING)
    if branch != "T":
        raise ValueError("unknown model")
    return {
        "temperature": 0.7,
        "top_p": 1.0,
        "top_k": 0,
        "min_p": 0.0,
        "repeat_penalty": 1.0,
    }


def resolve_runtime_settings(
    branch: str,
    model: str | Path,
    draft: str | Path | None = None,
    *,
    llama_url: str = "http://127.0.0.1:1235",
    llama_bin: str | Path | None = None,
    n_cpu_moe: int | None = None,
    env_file: Path | None = None,
) -> dict[str, Any]:
    """Resolve hybrid settings from OrchestratorConfig and apply branch options LAST."""
    base = OrchestratorConfig.resolve_hybrid_settings(
        explicit_engine="hybrid",
        explicit_quality_profile="easy",
        explicit_llama_url=llama_url,
        explicit_llama_bin=str(llama_bin) if llama_bin else None,
        explicit_llama_n_cpu_moe=n_cpu_moe,
        explicit_llama_autostart=False,
        env_file=env_file,
    )
    branch_opts = options(branch, model, draft)
    return {
        **base,
        **branch_opts,
        "llama_n_cpu_moe": n_cpu_moe,
    }


def streaming_sha256(path: Path, *, chunk_size: int = 8 * 1024 * 1024) -> str:
    """Compute SHA-256 of a potentially multi-GB GGUF file without loading it into RAM."""
    h = sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_model_file(
    branch: str,
    model_path: Path,
    *,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
    expected_arch: str | None = None,
    draft_path: Path | None = None,
    expected_draft_size: int | None = None,
    expected_draft_sha256: str | None = None,
) -> dict[str, Any]:
    """Verify GGUF size, streaming SHA-256, and architecture for G or T."""
    path = Path(model_path)
    if not path.is_file():
        raise FileNotFoundError(f"missing model file: {path.name}")
    if branch == "T":
        exp_size = T_EXPECTED_SIZE if expected_size is None else expected_size
        exp_sha = T_EXPECTED_SHA256 if expected_sha256 is None else expected_sha256
        exp_arch = T_EXPECTED_ARCH if expected_arch is None else expected_arch
    elif branch == "G":
        exp_size = expected_size
        exp_sha = expected_sha256
        exp_arch = expected_arch
    else:
        raise ValueError("unknown model")

    actual_size = path.stat().st_size
    if exp_size is not None and actual_size != exp_size:
        raise ValueError(f"model size mismatch: {actual_size} != {exp_size}")
    actual_sha = streaming_sha256(path)
    if exp_sha and actual_sha.lower() != exp_sha.lower():
        raise ValueError("model SHA-256 mismatch")
    caps = inspect_gguf_capabilities(path)
    if exp_arch and caps.architecture != exp_arch:
        raise ValueError(
            f"model architecture mismatch: {caps.architecture!r} != {exp_arch!r}"
        )
    result: dict[str, Any] = {
        "branch": branch,
        "size": actual_size,
        "sha256": actual_sha,
        "architecture": caps.architecture,
    }
    if draft_path is not None:
        dp = Path(draft_path)
        if not dp.is_file():
            raise FileNotFoundError(f"missing draft file: {dp.name}")
        d_size = dp.stat().st_size
        if expected_draft_size is not None and d_size != expected_draft_size:
            raise ValueError(f"draft size mismatch: {d_size} != {expected_draft_size}")
        d_sha = streaming_sha256(dp)
        if expected_draft_sha256 and d_sha.lower() != expected_draft_sha256.lower():
            raise ValueError("draft SHA-256 mismatch")
        result["draft"] = {"size": d_size, "sha256": d_sha}
    return result


def build_runtime_pair(
    branch: str,
    model_path: Path,
    draft_path: Path | None,
    *,
    machine: str,
    ctx_size: int,
    base_url: str = "http://127.0.0.1:1235",
    llama_bin: Path | None = None,
    n_cpu_moe: int | None = None,
    transport: httpx.BaseTransport | None = None,
    popen_factory: Any = None,
    log_path: Path | None = None,
) -> tuple[LlamaServerManager, LlamaServerRunner]:
    """Create a loopback manager and runner sharing ctx_size and branch options."""
    if machine not in {"windows", "mac"}:
        raise ValueError(f"unknown machine: {machine!r}")
    if machine == "mac":
        effective_n_cpu_moe: int | None = 0 if n_cpu_moe is None else int(n_cpu_moe)
    else:
        effective_n_cpu_moe = None if n_cpu_moe is None else int(n_cpu_moe)

    opts = options(branch, model_path, draft_path)
    checked_url = validate_loopback_url(base_url)
    manager = LlamaServerManager(
        base_url=checked_url,
        llama_bin=llama_bin,
        llama_model=opts["llama_model"],
        llama_mtp_model=opts["llama_mtp_model"],
        mtp_disabled=opts["llama_mtp_disabled"],
        mtp_model_explicit=opts["llama_mtp_model_explicit"],
        llama_lora=None,
        n_cpu_moe=effective_n_cpu_moe,
        ctx_size=int(ctx_size),
        autostart=True,
        log_path=log_path,
        transport=transport,
        popen_factory=popen_factory,
    )
    runner = LlamaServerRunner(
        base_url=checked_url,
        llama_model=opts["llama_model"],
        ctx_size=int(ctx_size),
        transport=transport,
    )
    return manager, runner


def assert_no_foreign_server(manager: LlamaServerManager) -> None:
    """Refuse to attach or kill a pre-existing server listening on the loopback URL."""
    if manager.is_healthy():
        raise RuntimeError(
            f"foreign llama-server already running at {manager.base_url}; refusing to attach"
        )


def start_owned_server(manager: LlamaServerManager) -> None:
    """Start a fresh server only if no foreign server is already healthy on the port."""
    assert_no_foreign_server(manager)
    manager.start()
    if not manager.owned_process:
        raise RuntimeError("server started without ownership")


def stop_owned_server(manager: LlamaServerManager) -> None:
    """Stop the server ONLY if it was spawned by this run."""
    if manager.owned_process:
        manager.stop()


def count_prompt(
    runner: LlamaServerRunner,
    messages: list[dict[str, str]],
    *,
    expected_prompt_tokens: int | None = None,
    add_special: bool = False,
) -> int:
    """Render messages via /apply-template and count exact tokens via /tokenize."""
    with httpx.Client(
        base_url=runner.base_url,
        trust_env=False,
        timeout=min(30.0, runner.timeout_seconds),
        transport=runner._transport,  # noqa: SLF001
    ) as client:
        tpl_resp = client.post(
            "/apply-template",
            json={"messages": messages},
        )
        if tpl_resp.status_code != 200:
            raise RuntimeError(
                f"/apply-template failed with HTTP {tpl_resp.status_code}"
            )
        rendered = tpl_resp.json().get("prompt")
        if not isinstance(rendered, str):
            raise RuntimeError("/apply-template missing string 'prompt'")

        tok_resp = client.post(
            "/tokenize",
            json={
                "content": rendered,
                "add_special": add_special,
                "parse_special": True,
            },
        )
        if tok_resp.status_code != 200:
            raise RuntimeError(f"/tokenize failed with HTTP {tok_resp.status_code}")
        tokens = tok_resp.json().get("tokens")
        if not isinstance(tokens, list):
            raise RuntimeError("/tokenize missing 'tokens' list")

    count = len(tokens)
    if expected_prompt_tokens is not None and count != int(expected_prompt_tokens):
        raise ValueError(
            f"tokenizer prompt count mismatch: /tokenize={count} != server={expected_prompt_tokens}"
        )
    return count


def inspect_cjk_logit_bias(model_path: Path) -> dict[str, Any]:
    """Summarize CJK logit-bias IDs loaded from a GGUF tokenizer without modifying weights."""
    ids, bias_map = load_cjk_logit_bias(Path(model_path), bias=-100.0)
    return {
        "blocked_count": len(ids),
        "bias_entries": len(bias_map),
        "sample_ids": sorted(ids)[:10],
    }
