"""Factory helper forwarding explicit runtime and profile into BookOrchestrator."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any


def make_factory(
    pipeline_type: Callable[..., Any],
    manager: Any,
    runner: Any,
    **profile: Any,
) -> Callable[..., Any]:
    """Bind manager, runner, and profile kwargs without persisting callables in checkpoints."""
    return partial(pipeline_type, llama_manager=manager, llama_runner=runner, **profile)
