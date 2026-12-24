from __future__ import annotations

from pathlib import Path
import pytest
import yaml

from tools.local_benchmark.config import (
    DEFAULT_CONFIG_PATH,
    BenchmarkConfig,
    load_benchmark_config,
)


def test_load_default_shortlist_manifest() -> None:
    cfg = load_benchmark_config(DEFAULT_CONFIG_PATH)
    assert isinstance(cfg, BenchmarkConfig)
    assert cfg.source_book == "books/kiem-lai"
    assert cfg.start_chapter == 4
    assert cfg.end_chapter == 8
    assert cfg.lm_studio_base_url == "http://127.0.0.1:1234"
    keys = [m.key for m in cfg.models]
    assert keys == [
        "qwen3.5-9b",
        "gemma-4-12b-it",
        "hy-mt1.5-7b",
        "qwen3.5-35b-a3b",
        "gemma-4-26b-a4b",
    ]
    by_key = {m.key: m for m in cfg.models}
    assert by_key["hy-mt1.5-7b"].adapter == "hy_mt_terminology"
    assert by_key["hy-mt1.5-7b"].chunk_max_cjk == 2500
    assert by_key["qwen3.5-9b"].extra_body == {
        "chat_template_kwargs": {"enable_thinking": False}
    }
    assert by_key["qwen3.5-35b-a3b"].gpu_offload == "auto"
    assert by_key["gemma-4-26b-a4b"].gpu_offload == "auto"


def test_config_rejects_duplicate_keys_and_invalid_adapter(tmp_path: Path) -> None:
    dup_path = tmp_path / "dup.yaml"
    dup_path.write_text(
        yaml.safe_dump(
            {
                "models": [
                    {
                        "key": "m1",
                        "display_name": "M1",
                        "lms_model_id": "m1-gguf",
                        "adapter": "general_novel",
                    },
                    {
                        "key": "m1",
                        "display_name": "M1 Dup",
                        "lms_model_id": "m1-dup-gguf",
                        "adapter": "general_novel",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate model key"):
        load_benchmark_config(dup_path)

    bad_adapter_path = tmp_path / "bad.yaml"
    bad_adapter_path.write_text(
        yaml.safe_dump(
            {
                "models": [
                    {
                        "key": "m1",
                        "display_name": "M1",
                        "lms_model_id": "m1-gguf",
                        "adapter": "unknown_adapter",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(Exception):
        load_benchmark_config(bad_adapter_path)
