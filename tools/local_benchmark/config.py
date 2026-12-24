from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "tools" / "local_llm_shortlist.yaml"
DEFAULT_RUNS_ROOT = REPO_ROOT / ".tmp" / "local-benchmark"

AdapterName = Literal["general_novel", "hy_mt_terminology"]


class ModelSpec(BaseModel):
    """Configuration entry for a single local LLM candidate."""

    key: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    lms_model_id: str = Field(min_length=1)
    adapter: AdapterName
    context_length: int = Field(default=16384, ge=2048)
    gpu_offload: str | float = "auto"
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    top_p: float = Field(default=0.9, gt=0.0, le=1.0)
    max_tokens: int = Field(default=8192, ge=256)
    chunk_max_cjk: int | None = Field(default=None, ge=200)
    extra_body: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""

    @field_validator("gpu_offload", mode="before")
    @classmethod
    def _reject_bool_offload(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(
                "gpu_offload cannot be a boolean; quote 'off' in YAML or use "
                "'auto', 'max', or a ratio between 0.0 and 1.0"
            )
        return value

    @model_validator(mode="after")
    def _validate_defaults_and_offload(self) -> ModelSpec:
        if isinstance(self.gpu_offload, bool):
            raise ValueError(
                "gpu_offload cannot be a boolean; quote 'off' in YAML or use "
                "'auto', 'max', or a ratio between 0.0 and 1.0"
            )
        if isinstance(self.gpu_offload, str):
            if self.gpu_offload not in {"auto", "max", "off"}:
                try:
                    ratio = float(self.gpu_offload)
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid gpu_offload '{self.gpu_offload}'; expected 'auto', 'max', 'off', or 0.0..1.0"
                    ) from exc
                if not 0.0 <= ratio <= 1.0:
                    raise ValueError(
                        f"gpu_offload ratio must be between 0.0 and 1.0, got {ratio}"
                    )
        else:
            if not 0.0 <= float(self.gpu_offload) <= 1.0:
                raise ValueError(
                    f"gpu_offload ratio must be between 0.0 and 1.0, got {self.gpu_offload}"
                )
        if self.adapter == "hy_mt_terminology" and self.chunk_max_cjk is None:
            self.chunk_max_cjk = 2500
        return self


class BenchmarkConfig(BaseModel):
    """Top-level configuration loaded from the shortlist YAML manifest."""

    source_book: str = "books/kiem-lai"
    start_chapter: int = Field(default=4, ge=1)
    end_chapter: int = Field(default=8, ge=1)
    lm_studio_base_url: str = "http://127.0.0.1:1234"
    load_timeout_seconds: int = Field(default=180, ge=10)
    request_timeout_seconds: int = Field(default=600, ge=30)
    models: list[ModelSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_range_and_unique_keys(self) -> BenchmarkConfig:
        if self.end_chapter < self.start_chapter:
            raise ValueError(
                f"end_chapter ({self.end_chapter}) must be >= start_chapter ({self.start_chapter})"
            )
        seen: set[str] = set()
        for spec in self.models:
            if spec.key in seen:
                raise ValueError(f"Duplicate model key in manifest: '{spec.key}'")
            seen.add(spec.key)
        return self


def load_benchmark_config(path: Path | str = DEFAULT_CONFIG_PATH) -> BenchmarkConfig:
    """Load and validate a BenchmarkConfig from YAML."""
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Benchmark config not found: {cfg_path}")
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Benchmark config must be a YAML mapping: {cfg_path}")
    return BenchmarkConfig.model_validate(data)
