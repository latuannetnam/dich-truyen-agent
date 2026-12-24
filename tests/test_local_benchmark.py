from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import subprocess
import time as _time

import httpx
import pytest
import yaml

from dich_truyen_agent.models import QAFinding, QAFindingType, QAReport
from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult
from dich_truyen_agent.storage import sha256_file
from tools.local_benchmark.cli import main as cli_main
from tools.local_benchmark.config import (
    DEFAULT_CONFIG_PATH,
    BenchmarkConfig,
    ModelSpec,
    load_benchmark_config,
)
from tools.local_benchmark.hardware import (
    GpuSample,
    HardwareSampler,
    parse_nvidia_smi_csv,
)
from tools.local_benchmark.lmstudio import (
    CompletionResponse,
    LMStudioClient,
    _extract_decode_speed,
    list_local_models,
    load_model,
    match_local_model,
    unload_all_models,
    validate_loopback_url,
    wait_for_model_ready,
)
from tools.local_benchmark.prompts import (
    build_general_novel_messages,
    build_hy_mt_messages,
    parse_general_novel_output,
    split_cjk_chunks,
    strip_thinking_blocks,
)
from tools.local_benchmark.report import (
    compute_weighted_score,
    evaluate_decision_gate,
    extract_parallel_excerpts,
    generate_markdown_report,
    prepare_blind_judge_bundle,
    run_blind_judge,
)
from tools.local_benchmark.runner import (
    ChapterBenchmarkRecord,
    ModelBenchmarkResult,
    _summarize_model_result,
    run_benchmark_suite,
    run_model_benchmark,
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


def test_validate_loopback_url_allows_local_and_rejects_external() -> None:
    assert validate_loopback_url("http://127.0.0.1:1234") == "http://127.0.0.1:1234"
    assert validate_loopback_url("http://localhost:1234/") == "http://localhost:1234"
    assert validate_loopback_url("http://[::1]:1234") == "http://[::1]:1234"
    for bad in [
        "https://api.openai.com",
        "http://192.168.1.10:1234",
        "http://example.com:1234",
        "https://127.0.0.1:1234",
        "ftp://127.0.0.1:1234",
    ]:
        with pytest.raises(ValueError, match="loopback"):
            validate_loopback_url(bad)


def test_lmstudio_client_chat_completion_and_stats_extraction() -> None:
    captured_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3.5-9b"}]})
        if request.url.path == "/v1/chat/completions":
            captured_payload.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "Xin chào"}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 80},
                    "stats": {"tokens_per_second": 52.4},
                },
            )
        return httpx.Response(404)

    client = LMStudioClient(
        "http://127.0.0.1:1234",
        transport=httpx.MockTransport(handler),
    )
    assert client.list_loaded_models() == ["qwen3.5-9b"]
    resp = client.chat_completion(
        model="qwen3.5-9b",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.2,
        top_p=0.9,
        max_tokens=512,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    assert resp.content == "Xin chào"
    assert resp.prompt_tokens == 120
    assert resp.completion_tokens == 80
    assert resp.decode_tok_per_s == pytest.approx(52.4)
    assert captured_payload["stream"] is False
    assert captured_payload["chat_template_kwargs"] == {"enable_thinking": False}
    client.close()


def test_lms_cli_list_load_unload_and_wait() -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[:2] == ["lms", "ls"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=(
                    "LLM                     PARAMS    ARCH       SIZE       DEVICE\n"
                    "unsloth/qwen3.5-9b-gguf 9B        qwen3      6.50 GB    Local\n"
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    models = list_local_models(runner=fake_run)
    assert "unsloth/qwen3.5-9b-gguf" in models
    assert match_local_model("qwen3.5-9b", models) == "unsloth/qwen3.5-9b-gguf"
    assert match_local_model("nonexistent-model", models) is None

    unload_all_models(runner=fake_run)
    load_model(
        "unsloth/qwen3.5-9b-gguf",
        context_length=16384,
        gpu_offload="max",
        identifier="qwen3.5-9b",
        runner=fake_run,
    )
    assert calls[-2] == ["lms", "unload", "--all"]
    assert calls[-1] == [
        "lms",
        "load",
        "unsloth/qwen3.5-9b-gguf",
        "-c",
        "16384",
        "--gpu",
        "max",
        "--identifier",
        "qwen3.5-9b",
        "-y",
    ]

    seq = iter([[], ["qwen3.5-9b"]])

    def fake_handler(request: httpx.Request) -> httpx.Response:
        ids = next(seq)
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    client = LMStudioClient(
        "http://127.0.0.1:1234",
        transport=httpx.MockTransport(fake_handler),
    )
    assert wait_for_model_ready(
        client, "qwen3.5-9b", timeout_seconds=5, poll_interval=0.0
    )
    client.close()


def test_strip_thinking_blocks_closed_and_unclosed() -> None:
    cleaned, leaked = strip_thinking_blocks("<think>nháp</think>\nXin chào")
    assert leaked is True
    assert cleaned == "Xin chào"

    cleaned2, leaked2 = strip_thinking_blocks("Trước<think>chưa đóng")
    assert leaked2 is True
    assert cleaned2 == "Trước"

    cleaned3, leaked3 = strip_thinking_blocks("Bản dịch sạch")
    assert leaked3 is False
    assert cleaned3 == "Bản dịch sạch"


def test_general_novel_prompt_and_parser_with_malformed_yaml() -> None:
    msgs = build_general_novel_messages(
        chapter_id=4,
        style_data={
            "name": "tien_hiep",
            "description": "Phong cách tiên hiệp",
            "guidelines": ["Dùng hắn"],
            "vocabulary": {"金丹": "Kim Đan"},
        },
        glossary_context_text="terms:\n  陈平安:\n    translation: Trần Bình An\n",
        prev_tail_text="Trần Bình An khẽ gật đầu.",
        raw_text="第四章 山中人\n\n陈平安抬头看天。",
    )
    assert len(msgs) == 2
    assert msgs[0]["role"] == "system"
    assert "tien_hiep" in msgs[0]["content"]
    assert "===TRANSLATION===" in msgs[0]["content"]
    assert "Trần Bình An" in msgs[1]["content"]

    raw_out = (
        "<think>suy nghĩ</think>\n"
        "===TRANSLATION===\n"
        "# Chương 4: Người Trong Núi\n\n"
        "Trần Bình An ngẩng đầu nhìn trời.\n"
        "===GLOSSARY_YAML===\n"
        "invalid: [unclosed\n"
    )
    parsed = parse_general_novel_output(raw_out)
    assert parsed.thinking_leaked is True
    assert parsed.format_delimiter_missing is False
    assert parsed.glossary_yaml_invalid is True
    assert parsed.translation_text.startswith("# Chương 4: Người Trong Núi")
    assert parsed.proposals == {}

    valid_yaml_out = (
        "===TRANSLATION===\n"
        "# Chương 4: Người Trong Núi\n\n"
        "Trần Bình An ngẩng đầu nhìn trời.\n"
        "===GLOSSARY_YAML===\n"
        "```yaml\n"
        "山中人:\n"
        "  translation: Người Trong Núi\n"
        "  category: other\n"
        "```\n"
    )
    parsed_ok = parse_general_novel_output(valid_yaml_out)
    assert parsed_ok.glossary_yaml_invalid is False
    assert "山中人" in parsed_ok.proposals
    assert parsed_ok.proposals["山中人"].translation == "Người Trong Núi"


def test_hy_mt_chunking_and_prompt_contract() -> None:
    para = "陈平安" * 100  # 300 CJK chars
    text = "\n\n".join([para] * 10)  # 3000 CJK chars
    chunks = split_cjk_chunks(text, max_cjk=1000)
    assert len(chunks) >= 3
    assert all(len(c) > 0 for c in chunks)
    assert "\n\n".join(chunks) == text

    msgs = build_hy_mt_messages(
        glossary_pairs=[("陈平安", "Trần Bình An"), ("金丹", "Kim Đan")],
        context_snippet="Trần Bình An bước vào ngõ.",
        source_text="陈平安停下脚步。",
        include_header_hint=True,
        chapter_id=4,
    )
    assert len(msgs) == 1
    assert msgs[0]["role"] == "user"
    assert "陈平安 => Trần Bình An" in msgs[0]["content"]
    assert "GLOSSARY_YAML" not in msgs[0]["content"]


def test_parse_nvidia_smi_csv() -> None:
    sample = parse_nvidia_smi_csv("8192, 95, 68\n")
    assert sample == GpuSample(memory_used_mb=8192.0, gpu_util_pct=95.0, temp_c=68.0)
    assert parse_nvidia_smi_csv("invalid line") is None


def test_hardware_sampler_aggregates_peaks_and_baseline() -> None:
    gpu_seq = iter(
        [
            GpuSample(2900.0, 5.0, 40.0),
            GpuSample(8100.0, 80.0, 62.0),
            GpuSample(9400.0, 100.0, 71.0),
        ]
    )
    ram_seq = iter([18.5, 29.0, 31.2])

    def next_gpu() -> GpuSample | None:
        return next(gpu_seq, GpuSample(9400.0, 100.0, 71.0))

    def next_ram() -> float | None:
        return next(ram_seq, 31.2)

    with HardwareSampler(
        interval_seconds=0.01,
        gpu_probe=next_gpu,
        ram_probe=next_ram,
    ) as sampler:
        _time.sleep(0.05)

    metrics = sampler.metrics
    assert metrics.vram_baseline_mb == 2900.0
    assert metrics.vram_peak_mb == 9400.0
    assert metrics.gpu_temp_peak_c == 71.0
    assert metrics.ram_peak_gb == 31.2
    assert metrics.sample_count >= 2


def _create_mini_source_book(root: Path) -> Path:
    src = root / "mini-kiem-lai"
    (src / "raw").mkdir(parents=True)
    (src / "translations").mkdir(parents=True)
    (src / "reports").mkdir(parents=True)

    chapters = []
    state_chapters = []
    for cid in range(1, 6):
        raw_name = f"{cid:04d}-chuong-{cid:04d}.txt"
        raw_text = f"第{cid}章 测试\n\n" + (
            "陈平安走在泥瓶巷中，抬头望着青天白云，心中思索着未来。" * 8
        )
        raw_path = src / "raw" / raw_name
        raw_path.write_text(raw_text, encoding="utf-8")

        vi_text = (
            f"# Chương {cid}: Thử Nghiệm {cid}\n\n"
            + (
                "Trần Bình An bước đi trong ngõ Nê Bình, ngẩng đầu nhìn trời xanh mây trắng, "
                "trong lòng suy nghĩ về tương lai phía trước. " * 8
            ).strip()
            + "\n"
        )
        vi_path = src / "translations" / raw_name
        vi_path.write_text(vi_text, encoding="utf-8")

        chapters.append(
            {
                "chapter_id": cid,
                "slug": f"chuong-{cid:04d}",
                "source_url": f"https://example.com/{cid}.html",
                "original_title": f"第{cid}章 测试",
                "raw_filename": raw_name,
                "translation_filename": raw_name,
            }
        )
        state_chapters.append(
            {
                "chapter_id": cid,
                "raw": {
                    "status": "completed",
                    "canonical_path": f"raw/{raw_name}",
                    "sha256": sha256_file(raw_path),
                    "updated_at": "2026-12-01T00:00:00Z",
                    "error": None,
                },
                "translation": {
                    "status": "completed",
                    "canonical_path": f"translations/{raw_name}",
                    "sha256": sha256_file(vi_path),
                    "updated_at": "2026-12-01T00:00:00Z",
                    "error": None,
                },
            }
        )

    (src / "book.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "book_slug": "mini-kiem-lai",
                "source_url": "https://example.com/index.html",
                "title": "剑来",
                "author": "烽火戏诸侯",
                "translated_title": "Kiếm Lai",
                "translated_author": "Phong Hỏa Hí Chư Hầu",
                "scope_managed": False,
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (src / "chapters.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "chapters": chapters},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (src / "state.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "chapters": state_chapters},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (src / "style.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "tien_hiep",
                "description": "Phong cách tiên hiệp",
                "guidelines": ["Dùng hắn"],
                "vocabulary": {},
                "tone": "archaic",
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (src / "glossary.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "terms": {
                    "陈平安": {
                        "translation": "Trần Bình An",
                        "category": "character",
                        "source": "chapter_1_proposal",
                        "is_canonical": True,
                        "narrator_pronoun": "hắn",
                    }
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return src


class _FakeLMClient:
    def __init__(self) -> None:
        self.calls: list[list[dict[str, str]]] = []

    def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        top_p: float,
        max_tokens: int,
        extra_body: dict | None = None,
    ) -> CompletionResponse:
        self.calls.append(messages)
        if len(self.calls) == 1:
            # Ch.4 fails due to stray CJK ideograph -> triggers fallback seeding
            body = "===TRANSLATION===\n# Chương 4: Bản Nháp Lỗi\n\n" + (
                "Trần Bình An bước đi trong ngõ Nê Bình, ngẩng đầu nhìn 剑 trời xanh. "
                * 8
            )
        else:
            # Ch.5 passes cleanly and should receive Ch.4 baseline prev_tail
            body = (
                "===TRANSLATION===\n"
                "# Chương 5: Thành Công\n\n"
                + (
                    "Trần Bình An lặng lẽ tiến bước, gió đêm thổi qua mái hiên cũ kỹ trong ngõ Nê Bình. "
                    * 8
                )
                + "\n===GLOSSARY_YAML===\n"
                "泥瓶巷:\n"
                "  translation: ngõ Nê Bình\n"
                "  category: location\n"
            )
        return CompletionResponse(
            content=body,
            wall_seconds=1.5,
            prompt_tokens=300,
            completion_tokens=200,
            decode_tok_per_s=45.0,
            stats_source="lmstudio_stats",
        )


def test_runner_pass_and_fail_fallback_preserves_chain_and_resume(
    tmp_path: Path,
) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="fake-model",
                display_name="Fake Model",
                lms_model_id="fake-model",
                adapter="general_novel",
            )
        ],
    )
    fake_client = _FakeLMClient()
    result = run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="r1",
        runs_root=runs_root,
        client=fake_client,  # type: ignore[arg-type]
        model_identifier="fake-model",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(3000.0, 50.0, 55.0),
            ram_probe=lambda: 20.0,
        ),
    )
    assert result.status == "completed"
    assert len(result.chapters) == 2
    ch4, ch5 = result.chapters
    assert ch4.attempt_1_passed is False
    assert ch4.escalated_fallback is True
    assert "cjk_residue" in ch4.failure_buckets
    assert (runs_root / "r1" / "fake-model" / "failed_drafts" / "ch4.txt").is_file()

    # Ch.5 prompt must contain baseline Ch.4 text because of Pattern-A fallback
    assert (
        "Trần Bình An bước đi trong ngõ Nê Bình" in fake_client.calls[1][1]["content"]
    )
    assert ch5.attempt_1_passed is True
    assert ch5.escalated_fallback is False
    assert result.attempt_1_pass_count == 1
    assert result.attempt_1_pass_rate == pytest.approx(0.5)
    assert result.new_glossary_terms_accepted == 1

    # Resume skips completed model without calling LM Studio again
    resumed = run_benchmark_suite(
        config=cfg,
        run_id="r1",
        runs_root=runs_root,
        resume=True,
        auto_load=False,
        model_filter=["fake-model"],
        client_factory=lambda _: (_ for _ in ()).throw(
            AssertionError("should not invoke client when resuming completed model")
        ),
    )
    assert len(resumed) == 1
    assert resumed[0].status == "completed"


def test_extract_parallel_excerpts_and_blind_judge_roundtrip(tmp_path: Path) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="m-alpha",
                display_name="Model Alpha",
                lms_model_id="m-alpha",
                adapter="general_novel",
            )
        ],
    )
    fake_client = _FakeLMClient()
    run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="r2",
        runs_root=runs_root,
        client=fake_client,  # type: ignore[arg-type]
        model_identifier="m-alpha",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(3000.0, 40.0, 50.0),
            ram_probe=lambda: 18.0,
        ),
    )

    excerpts_path = extract_parallel_excerpts(
        config=cfg, run_id="r2", runs_root=runs_root
    )
    assert excerpts_path.is_file()
    excerpts_md = excerpts_path.read_text(encoding="utf-8")
    assert "agy_baseline" in excerpts_md
    assert "m-alpha" in excerpts_md
    assert "[FAILED-DRAFT]" in excerpts_md

    blind_dir_1 = prepare_blind_judge_bundle(
        config=cfg, run_id="r2", runs_root=runs_root, seed=20261224
    )
    bundle_dir = blind_dir_1 / "bundle"
    key_1 = json.loads((blind_dir_1 / "blind-key.json").read_text(encoding="utf-8"))
    assert not (bundle_dir / "blind-key.json").exists()
    assert (bundle_dir / "judge-prompt.md").is_file()
    assert (bundle_dir / "raw_excerpts.md").is_file()
    assert (bundle_dir / "candidate_A.md").is_file()
    assert (bundle_dir / "candidate_B.md").is_file()
    prompt_text = (bundle_dir / "judge-prompt.md").read_text(encoding="utf-8")
    assert (bundle_dir / "raw_excerpts.md").resolve().as_posix() in prompt_text
    assert (bundle_dir / "candidate_A.md").resolve().as_posix() in prompt_text
    assert (bundle_dir / "candidate_B.md").resolve().as_posix() in prompt_text
    for cand_file in bundle_dir.glob("candidate_*.md"):
        assert "[FAILED-DRAFT]" not in cand_file.read_text(encoding="utf-8")

    # Plant stale candidate and stale scores; re-running must clear both.
    stale_cand = bundle_dir / "candidate_Z.md"
    stale_cand.write_text("stale candidate", encoding="utf-8")
    stale_scores = blind_dir_1 / "blind-scores.json"
    stale_scores.write_text('{"scores": {"Z": {}}}', encoding="utf-8")

    blind_dir_2 = prepare_blind_judge_bundle(
        config=cfg, run_id="r2", runs_root=runs_root, seed=20261224
    )
    key_2 = json.loads((blind_dir_2 / "blind-key.json").read_text(encoding="utf-8"))
    assert key_1 == key_2
    assert set(key_1["mapping"].values()) == {"agy_baseline", "m-alpha"}
    assert not stale_cand.exists()
    assert not stale_scores.exists()


def test_excerpt_alignment_with_mismatched_paragraph_counts(tmp_path: Path) -> None:
    src = _create_mini_source_book(tmp_path)
    # Expand baseline Ch.5 to 12 paragraphs while candidate has only 2 paragraphs.
    ch5_name = "0005-chuong-0005.txt"
    long_base = "\n\n".join(
        ["# Chương 5: Thử Nghiệm 5"]
        + [f"Đoạn dẫn {i}." for i in range(1, 6)]
        + [f"“Hội thoại dài {i}.”" for i in range(1, 7)]
    )
    (src / "translations" / ch5_name).write_text(long_base + "\n", encoding="utf-8")
    long_raw = "\n\n".join(
        ["第5章 测试"]
        + [f"前段 {i}。" for i in range(1, 4)]
        + [f"“对话 {i}。”" for i in range(1, 4)]
    )
    (src / "raw" / ch5_name).write_text(long_raw + "\n", encoding="utf-8")

    runs_root = tmp_path / "runs"
    cand_file = runs_root / "r-align" / "m-short" / "ch5.txt"
    cand_file.parent.mkdir(parents=True, exist_ok=True)
    cand_file.write_text("# Chương 5\n\nNội dung ngắn duy nhất.\n", encoding="utf-8")
    result = ModelBenchmarkResult(
        run_id="r-align",
        model_key="m-short",
        display_name="Short Model",
        lms_model_id="m-short",
        adapter="general_novel",
        status="completed",
        started_at="2026-12-24T00:00:00Z",
        ended_at="2026-12-24T00:01:00Z",
        chapters=[
            ChapterBenchmarkRecord(
                chapter_id=5,
                attempt_1_passed=True,
                output_path=str(cand_file.resolve()),
            )
        ],
    )
    (runs_root / "r-align" / "m-short" / "benchmark-result.json").write_text(
        result.model_dump_json(), encoding="utf-8"
    )
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="m-short",
                display_name="Short Model",
                lms_model_id="m-short",
                adapter="general_novel",
            )
        ],
    )
    excerpts_md = extract_parallel_excerpts(
        config=cfg, run_id="r-align", runs_root=runs_root
    ).read_text(encoding="utf-8")
    assert "Nội dung ngắn duy nhất." in excerpts_md
    assert "对话" in excerpts_md
    assert "(trống)" in excerpts_md  # Ch.4 absent from candidate result


def test_run_blind_judge_envelope_and_failures(tmp_path: Path) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="m-alpha",
                display_name="Model Alpha",
                lms_model_id="m-alpha",
                adapter="general_novel",
            )
        ],
    )
    run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="r-judge",
        runs_root=runs_root,
        client=_FakeLMClient(),  # type: ignore[arg-type]
        model_identifier="m-alpha",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(3000.0, 40.0, 50.0),
            ram_probe=lambda: 18.0,
        ),
    )
    blind_dir = prepare_blind_judge_bundle(
        config=cfg, run_id="r-judge", runs_root=runs_root, seed=7
    )
    expected_bundle = blind_dir / "bundle"
    seen_workspaces: list[Path] = []
    stdout_log = tmp_path / "stdout.log"
    stderr_log = tmp_path / "stderr.log"
    stdout_log.write_text("", encoding="utf-8")
    stderr_log.write_text("", encoding="utf-8")
    now = datetime.now(UTC)

    payload = {
        "scores": {
            "A": {
                "semantic_fidelity": 8,
                "vietnamese_fluency": 8,
                "xianxia_register": 8,
                "pronoun_consistency": 8,
                "grammar_typography": 8,
                "comment": "ok",
            },
            "B": {
                "semantic_fidelity": 7,
                "vietnamese_fluency": 7,
                "xianxia_register": 7,
                "pronoun_consistency": 7,
                "grammar_typography": 7,
                "comment": "good",
            },
        }
    }

    class _FakeJudgeRunner:
        def __init__(self, result: HarnessRunResult) -> None:
            self._result = result

        def run_phase(self, **kwargs) -> HarnessRunResult:
            ws = Path(kwargs["workspace"])
            seen_workspaces.append(ws)
            assert not (ws / "blind-key.json").exists()
            return self._result

    envelope_res = HarnessRunResult(
        exit_code=0,
        started_at=now,
        ended_at=now,
        stdout_path=stdout_log,
        stderr_path=stderr_log,
        data={"result": f"```json\n{json.dumps(payload)}\n```"},
    )
    scores_path = run_blind_judge(
        run_id="r-judge",
        runs_root=runs_root,
        runner=_FakeJudgeRunner(envelope_res),  # type: ignore[arg-type]
    )
    assert seen_workspaces == [expected_bundle]
    assert scores_path == blind_dir / "blind-scores.json"
    assert json.loads(scores_path.read_text(encoding="utf-8")) == payload

    exit_fail = HarnessRunResult(
        exit_code=1,
        started_at=now,
        ended_at=now,
        stdout_path=stdout_log,
        stderr_path=stderr_log,
        failure_detail="boom",
    )
    with pytest.raises(RuntimeError, match="boom"):
        run_blind_judge(
            run_id="r-judge",
            runs_root=runs_root,
            runner=_FakeJudgeRunner(exit_fail),  # type: ignore[arg-type]
        )

    timeout_fail = HarnessRunResult(
        exit_code=None,
        timed_out=True,
        started_at=now,
        ended_at=now,
        stdout_path=stdout_log,
        stderr_path=stderr_log,
        failure_detail="deadline exceeded",
    )
    with pytest.raises(RuntimeError, match="deadline exceeded"):
        run_blind_judge(
            run_id="r-judge",
            runs_root=runs_root,
            runner=_FakeJudgeRunner(timeout_fail),  # type: ignore[arg-type]
        )


def test_markdown_report_pending_pass_conditional_and_non_completed(
    tmp_path: Path,
) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    run_dir = runs_root / "r-states"
    specs = [
        ModelSpec(
            key="m-pass",
            display_name="Pass Model",
            lms_model_id="m-pass",
            adapter="general_novel",
        ),
        ModelSpec(
            key="m-cond",
            display_name="Cond Model",
            lms_model_id="m-cond",
            adapter="general_novel",
        ),
        ModelSpec(
            key="m-skip",
            display_name="Skip Model",
            lms_model_id="m-skip",
            adapter="general_novel",
        ),
    ]
    cfg = BenchmarkConfig(
        source_book=str(src), start_chapter=4, end_chapter=5, models=specs
    )

    rows = [
        ModelBenchmarkResult(
            run_id="r-states",
            model_key="m-pass",
            display_name="Pass Model",
            lms_model_id="m-pass",
            adapter="general_novel",
            status="completed",
            started_at="2026-12-24T00:00:00Z",
            ended_at="2026-12-24T00:02:00Z",
            total_chapters=5,
            attempt_1_pass_count=4,
            attempt_1_pass_rate=0.8,
            avg_wall_seconds=120.0,
        ),
        ModelBenchmarkResult(
            run_id="r-states",
            model_key="m-cond",
            display_name="Cond Model",
            lms_model_id="m-cond",
            adapter="general_novel",
            status="completed",
            started_at="2026-12-24T00:00:00Z",
            ended_at="2026-12-24T00:05:00Z",
            total_chapters=5,
            attempt_1_pass_count=4,
            attempt_1_pass_rate=0.8,
            avg_wall_seconds=300.0,
        ),
        ModelBenchmarkResult(
            run_id="r-states",
            model_key="m-skip",
            display_name="Skip Model",
            lms_model_id="m-skip",
            adapter="general_novel",
            status="skipped_missing",
            started_at="2026-12-24T00:00:00Z",
            ended_at="2026-12-24T00:00:00Z",
        ),
    ]
    for row in rows:
        out = run_dir / row.model_key / "benchmark-result.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(row.model_dump_json(), encoding="utf-8")

    pending_md = tmp_path / "pending.md"
    generate_markdown_report(
        config=cfg, run_id="r-states", runs_root=runs_root, output_path=pending_md
    )
    pending_text = pending_md.read_text(encoding="utf-8")
    assert "PENDING_BLIND_JUDGE" in pending_text
    assert "| `Skip Model` | `general_novel` | `skipped_missing` | — |" in pending_text

    blind_dir = run_dir / "blind-judge"
    blind_dir.mkdir(parents=True, exist_ok=True)
    (blind_dir / "blind-key.json").write_text(
        json.dumps(
            {
                "seed": 1,
                "mapping": {"A": "agy_baseline", "B": "m-pass", "C": "m-cond"},
            }
        ),
        encoding="utf-8",
    )

    def _entry(val: int) -> dict[str, int | str]:
        return {
            "semantic_fidelity": val,
            "vietnamese_fluency": val,
            "xianxia_register": val,
            "pronoun_consistency": val,
            "grammar_typography": val,
            "comment": "ok",
        }

    (blind_dir / "blind-scores.json").write_text(
        json.dumps({"scores": {"A": _entry(9), "B": _entry(8), "C": _entry(8)}}),
        encoding="utf-8",
    )
    scored_md = tmp_path / "scored.md"
    generate_markdown_report(
        config=cfg, run_id="r-states", runs_root=runs_root, output_path=scored_md
    )
    scored_text = scored_md.read_text(encoding="utf-8")
    assert "**PASS**" in scored_text
    assert "**CONDITIONAL**" in scored_text
    assert "`skipped_missing`" in scored_text


def test_decision_gate_order_and_markdown_report(tmp_path: Path) -> None:
    score = compute_weighted_score(
        {
            "semantic_fidelity": 8,
            "vietnamese_fluency": 8,
            "xianxia_register": 8,
            "pronoun_consistency": 8,
            "grammar_typography": 8,
        }
    )
    assert score == pytest.approx(8.0)

    # REJECT takes precedence over PASS/CONDITIONAL
    assert (
        evaluate_decision_gate(
            attempt_1_pass_rate=0.4,
            avg_wall_seconds=50.0,
            blind_score=9.0,
            delta_vs_agy=0.0,
        )
        == "REJECT"
    )
    assert (
        evaluate_decision_gate(
            attempt_1_pass_rate=1.0,
            avg_wall_seconds=50.0,
            blind_score=7.0,
            delta_vs_agy=1.8,
        )
        == "REJECT"
    )
    assert (
        evaluate_decision_gate(
            attempt_1_pass_rate=0.8,
            avg_wall_seconds=120.0,
            blind_score=7.8,
            delta_vs_agy=0.7,
        )
        == "PASS"
    )
    assert (
        evaluate_decision_gate(
            attempt_1_pass_rate=0.8,
            avg_wall_seconds=300.0,
            blind_score=7.8,
            delta_vs_agy=0.7,
        )
        == "CONDITIONAL"
    )
    assert (
        evaluate_decision_gate(
            attempt_1_pass_rate=0.8,
            avg_wall_seconds=120.0,
            blind_score=None,
            delta_vs_agy=None,
        )
        == "PENDING_BLIND_JUDGE"
    )

    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="m-alpha",
                display_name="Model Alpha",
                lms_model_id="m-alpha",
                adapter="general_novel",
            )
        ],
    )
    run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="r3",
        runs_root=runs_root,
        client=_FakeLMClient(),  # type: ignore[arg-type]
        model_identifier="m-alpha",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(3000.0, 40.0, 50.0),
            ram_probe=lambda: 18.0,
        ),
    )
    blind_dir = prepare_blind_judge_bundle(
        config=cfg, run_id="r3", runs_root=runs_root, seed=42
    )
    mapping = json.loads((blind_dir / "blind-key.json").read_text(encoding="utf-8"))[
        "mapping"
    ]
    scores_payload: dict[str, dict[str, dict[str, int | str]]] = {"scores": {}}
    for label, name in mapping.items():
        val = 9 if name == "agy_baseline" else 8
        scores_payload["scores"][label] = {
            "semantic_fidelity": val,
            "vietnamese_fluency": val,
            "xianxia_register": val,
            "pronoun_consistency": val,
            "grammar_typography": val,
            "comment": "Good flow",
        }
    (blind_dir / "blind-scores.json").write_text(
        json.dumps(scores_payload, ensure_ascii=False), encoding="utf-8"
    )
    out_md = tmp_path / "report.md"
    generate_markdown_report(
        config=cfg, run_id="r3", runs_root=runs_root, output_path=out_md
    )
    content = out_md.read_text(encoding="utf-8")
    assert "Model Alpha" in content
    assert "8.00" in content
    assert "9.00" in content
    assert "REJECT" in content  # 1/2 = 50% < 60%


def test_cli_preflight_and_no_auto_load_validation(monkeypatch, capsys) -> None:
    monkeypatch.setattr("tools.local_benchmark.cli.server_is_running", lambda: True)
    monkeypatch.setattr(
        "tools.local_benchmark.cli.list_local_models",
        lambda: ["qwen3.5-9b-gguf"],
    )
    code = cli_main(["preflight"])
    assert code == 0
    out = capsys.readouterr().out
    assert "READY" in out
    assert "MISSING" in out

    # --no-auto-load with >1 model must exit non-zero
    code_err = cli_main(["run", "--run-id", "test-bad", "--no-auto-load"])
    assert code_err != 0


def test_cli_report_generates_markdown_and_blind_bundle(tmp_path: Path) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "source_book": str(src),
                "start_chapter": 4,
                "end_chapter": 5,
                "models": [
                    {
                        "key": "m-alpha",
                        "display_name": "Model Alpha",
                        "lms_model_id": "m-alpha",
                        "adapter": "general_novel",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cfg = load_benchmark_config(cfg_path)
    run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="rcli",
        runs_root=runs_root,
        client=_FakeLMClient(),  # type: ignore[arg-type]
        model_identifier="m-alpha",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(3000.0, 40.0, 50.0),
            ram_probe=lambda: 18.0,
        ),
    )
    out_md = tmp_path / "cli-report.md"
    code = cli_main(
        [
            "report",
            "--run-id",
            "rcli",
            "--config",
            str(cfg_path),
            "--runs-root",
            str(runs_root),
            "--prepare-blind-judge",
            "--seed",
            "77",
            "--output",
            str(out_md),
        ]
    )
    assert code == 0
    assert out_md.is_file()
    assert (runs_root / "rcli" / "excerpts.md").is_file()
    assert (runs_root / "rcli" / "blind-judge" / "blind-key.json").is_file()


def test_load_model_auto_omits_gpu_and_forwards_timeout() -> None:
    calls: list[tuple[list[str], dict]] = []

    def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    load_model(
        "unsloth/qwen3.5-35b-a3b-gguf",
        context_length=16384,
        gpu_offload="auto",
        identifier="qwen3.5-35b-a3b",
        timeout=123.0,
        runner=fake_run,
    )
    auto_cmd, auto_kwargs = calls[-1]
    assert "--gpu" not in auto_cmd
    assert auto_cmd == [
        "lms",
        "load",
        "unsloth/qwen3.5-35b-a3b-gguf",
        "-c",
        "16384",
        "--identifier",
        "qwen3.5-35b-a3b",
        "-y",
    ]
    assert auto_kwargs["timeout"] == 123.0

    load_model(
        "unsloth/qwen3.5-9b-gguf",
        context_length=16384,
        gpu_offload="max",
        identifier="qwen3.5-9b",
        timeout=45.0,
        runner=fake_run,
    )
    max_cmd, max_kwargs = calls[-1]
    assert "--gpu" in max_cmd
    assert max_cmd[max_cmd.index("--gpu") + 1] == "max"
    assert max_kwargs["timeout"] == 45.0


def test_lmstudio_client_trust_env_false_and_decode_speed_rejects_bool() -> None:
    client = LMStudioClient(
        "http://127.0.0.1:1234",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})),
    )
    try:
        assert client._client._trust_env is False
    finally:
        client.close()

    assert _extract_decode_speed(
        {"stats": {"tokens_per_second": True}}, completion_tokens=50, wall_seconds=2.0
    ) == (25.0, "wall_fallback")
    assert _extract_decode_speed(
        {"timings": {"predicted_per_second": True}},
        completion_tokens=0,
        wall_seconds=0.0,
    ) == (0.0, "unavailable")
    assert _extract_decode_speed(
        {"stats": {"tokens_per_second": False}}, completion_tokens=0, wall_seconds=1.0
    ) == (0.0, "unavailable")


def test_config_rejects_bool_offload_out_of_range_and_inverted_range(
    tmp_path: Path,
) -> None:
    for bad_bool in (False, True):
        with pytest.raises(ValueError, match="boolean"):
            ModelSpec(
                key="m1",
                display_name="M1",
                lms_model_id="m1",
                adapter="general_novel",
                gpu_offload=bad_bool,
            )

    # PyYAML 1.1 parses unquoted `off` as bool False.
    yaml_off = tmp_path / "unquoted-off.yaml"
    yaml_off.write_text(
        "models:\n"
        "  - key: m1\n"
        "    display_name: M1\n"
        "    lms_model_id: m1\n"
        "    adapter: general_novel\n"
        "    gpu_offload: off\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="boolean"):
        load_benchmark_config(yaml_off)

    for bad_ratio in (-0.1, 1.2, "1.5", "-0.2"):
        with pytest.raises(ValueError, match="between 0.0 and 1.0"):
            ModelSpec(
                key="m1",
                display_name="M1",
                lms_model_id="m1",
                adapter="general_novel",
                gpu_offload=bad_ratio,
            )

    with pytest.raises(ValueError, match="end_chapter"):
        BenchmarkConfig(
            start_chapter=8,
            end_chapter=4,
            models=[
                ModelSpec(
                    key="m1",
                    display_name="M1",
                    lms_model_id="m1",
                    adapter="general_novel",
                )
            ],
        )


def test_runner_timeout_and_runtime_error_preserve_wall_and_sampler_metrics(
    tmp_path: Path,
) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="m-fail",
                display_name="Fail Model",
                lms_model_id="m-fail",
                adapter="general_novel",
            )
        ],
    )

    class _FailingClient:
        def __init__(self) -> None:
            self.n = 0

        def chat_completion(self, **kwargs) -> CompletionResponse:
            self.n += 1
            _time.sleep(0.02)
            if self.n == 1:
                raise httpx.ReadTimeout("timed out on ch4")
            raise RuntimeError("boom on ch5")

    result = run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="r-fail",
        runs_root=runs_root,
        client=_FailingClient(),  # type: ignore[arg-type]
        model_identifier="m-fail",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(6400.0, 88.0, 72.0),
            ram_probe=lambda: 24.5,
        ),
    )
    ch4, ch5 = result.chapters
    assert ch4.failure_buckets == ["timeout"]
    assert ch4.wall_seconds >= 0.01
    assert ch4.vram_peak_mb == 6400.0
    assert ch4.gpu_temp_peak_c == 72.0
    assert ch4.ram_peak_gb == 24.5

    assert ch5.failure_buckets == ["runtime_error"]
    assert ch5.wall_seconds >= 0.01
    assert ch5.vram_peak_mb == 6400.0
    assert ch5.gpu_temp_peak_c == 72.0
    assert ch5.ram_peak_gb == 24.5


def test_runner_hy_mt_partial_chunk_metrics_preserved_on_failure(
    tmp_path: Path,
) -> None:
    src = _create_mini_source_book(tmp_path)
    ch4_raw = src / "raw" / "0004-chuong-0004.txt"
    long_para = "陈平安走在泥瓶巷中抬头望着青天白云。" * 10
    long_text = "第4章 长文\n\n" + "\n\n".join([long_para] * 6)
    ch4_raw.write_text(long_text, encoding="utf-8")
    # Keep state sha256 aligned with modified raw file.
    state_path = src / "state.yaml"
    state_data = yaml.safe_load(state_path.read_text(encoding="utf-8"))
    for ch in state_data["chapters"]:
        if ch["chapter_id"] == 4:
            ch["raw"]["sha256"] = sha256_file(ch4_raw)
    state_path.write_text(
        yaml.safe_dump(state_data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=4,
        models=[
            ModelSpec(
                key="m-hymt",
                display_name="HY-MT",
                lms_model_id="m-hymt",
                adapter="hy_mt_terminology",
                chunk_max_cjk=300,
            )
        ],
    )

    class _PartialHyMtClient:
        def __init__(self) -> None:
            self.calls = 0

        def chat_completion(self, **kwargs) -> CompletionResponse:
            self.calls += 1
            if self.calls == 1:
                return CompletionResponse(
                    content="Trần Bình An bước đi trong ngõ.",
                    wall_seconds=1.25,
                    prompt_tokens=111,
                    completion_tokens=222,
                    decode_tok_per_s=44.5,
                    stats_source="lmstudio_stats",
                )
            raise httpx.ReadTimeout("chunk 2 timeout")

    result = run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="r-hymt-partial",
        runs_root=tmp_path / "runs",
        client=_PartialHyMtClient(),  # type: ignore[arg-type]
        model_identifier="m-hymt",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(5100.0, 75.0, 66.0),
            ram_probe=lambda: 19.2,
        ),
    )
    ch4 = result.chapters[0]
    assert ch4.failure_buckets == ["timeout"]
    assert ch4.chunks_count >= 2
    assert ch4.wall_seconds >= 1.25
    assert ch4.prompt_tokens == 111
    assert ch4.completion_tokens == 222
    assert ch4.decode_tok_per_s == pytest.approx(44.5)
    assert ch4.stats_source == "lmstudio_stats"
    assert ch4.vram_peak_mb == 5100.0


def test_runner_failed_draft_write_error_does_not_double_seed_fallback(
    tmp_path: Path, monkeypatch
) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=4,
        models=[
            ModelSpec(
                key="m-draft-err",
                display_name="Draft Err",
                lms_model_id="m-draft-err",
                adapter="general_novel",
            )
        ],
    )
    fallback_calls: list[int] = []
    monkeypatch.setattr(
        "tools.local_benchmark.runner._seed_baseline_fallback_chapter",
        lambda ws, sb, cid: fallback_calls.append(cid),
    )
    real_write = __import__(
        "tools.local_benchmark.runner", fromlist=["atomic_write_text"]
    ).atomic_write_text

    def failing_write(path: Path, content: str) -> None:
        if "failed_drafts" in str(path):
            raise OSError("disk full")
        real_write(path, content)

    monkeypatch.setattr("tools.local_benchmark.runner.atomic_write_text", failing_write)

    with pytest.raises(OSError, match="disk full"):
        run_model_benchmark(
            config=cfg,
            model_spec=cfg.models[0],
            run_id="r-draft-err",
            runs_root=runs_root,
            client=_FakeLMClient(),  # type: ignore[arg-type]
            model_identifier="m-draft-err",
            sampler_factory=lambda: HardwareSampler(
                interval_seconds=0.01,
                gpu_probe=lambda: GpuSample(3000.0, 40.0, 50.0),
                ram_probe=lambda: 18.0,
            ),
        )
    assert fallback_calls == []


def test_suite_wires_timeouts_and_skips_lms_when_resumed_completed(
    tmp_path: Path, monkeypatch
) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=4,
        load_timeout_seconds=123,
        request_timeout_seconds=321,
        models=[
            ModelSpec(
                key="m1",
                display_name="Model 1",
                lms_model_id="m1-gguf",
                adapter="general_novel",
            )
        ],
    )

    seen_timeouts: list[float] = []
    lms_calls: list[tuple[list[str], dict]] = []

    class _SpyClient:
        def __init__(self, base_url: str, *, timeout_seconds: float = 600.0) -> None:
            seen_timeouts.append(timeout_seconds)

        def __enter__(self) -> _SpyClient:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def list_loaded_models(self) -> list[str]:
            return ["m1"]

    def fake_lms(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        lms_calls.append((cmd, kwargs))
        if cmd[:2] == ["lms", "ls"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="m1-gguf 9B qwen 5 GB Local\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr("tools.local_benchmark.runner.LMStudioClient", _SpyClient)
    monkeypatch.setattr(
        "tools.local_benchmark.runner.run_model_benchmark",
        lambda **kwargs: ModelBenchmarkResult(
            run_id=kwargs["run_id"],
            model_key=kwargs["model_spec"].key,
            display_name=kwargs["model_spec"].display_name,
            lms_model_id=kwargs["model_spec"].lms_model_id,
            adapter=kwargs["model_spec"].adapter,
            status="completed",
            started_at="2026-12-24T00:00:00Z",
            ended_at="2026-12-24T00:01:00Z",
        ),
    )

    # Auto-load path forwards load_timeout_seconds and request_timeout_seconds.
    run_benchmark_suite(
        config=cfg,
        run_id="r-timeouts",
        runs_root=runs_root,
        auto_load=True,
        lms_runner=fake_lms,
    )
    load_entries = [(c, kw) for c, kw in lms_calls if c[:2] == ["lms", "load"]]
    assert len(load_entries) == 1
    assert load_entries[0][1]["timeout"] == 123
    assert seen_timeouts == [321]

    # --no-auto-load path also wires request_timeout_seconds.
    seen_timeouts.clear()
    run_benchmark_suite(
        config=cfg,
        run_id="r-no-auto-timeout",
        runs_root=runs_root,
        auto_load=False,
        model_filter=["m1"],
        lms_runner=fake_lms,
    )
    assert seen_timeouts == [321]

    # Resuming when all models are already completed skips lms ls and unload.
    completed_path = runs_root / "r-resumed" / "m1" / "benchmark-result.json"
    completed_path.parent.mkdir(parents=True, exist_ok=True)
    completed_path.write_text(
        ModelBenchmarkResult(
            run_id="r-resumed",
            model_key="m1",
            display_name="Model 1",
            lms_model_id="m1-gguf",
            adapter="general_novel",
            status="completed",
            started_at="2026-12-24T00:00:00Z",
            ended_at="2026-12-24T00:01:00Z",
        ).model_dump_json(),
        encoding="utf-8",
    )
    lms_calls.clear()
    resumed = run_benchmark_suite(
        config=cfg,
        run_id="r-resumed",
        runs_root=runs_root,
        auto_load=True,
        resume=True,
        lms_runner=fake_lms,
    )
    assert len(resumed) == 1
    assert resumed[0].status == "completed"
    assert lms_calls == []

    # Missing model does not trigger unload_all_models.
    lms_calls.clear()
    missing_cfg = cfg.model_copy(
        update={
            "models": [
                ModelSpec(
                    key="m-missing",
                    display_name="Missing",
                    lms_model_id="does-not-exist",
                    adapter="general_novel",
                )
            ]
        }
    )
    skipped = run_benchmark_suite(
        config=missing_cfg,
        run_id="r-missing",
        runs_root=runs_root,
        auto_load=True,
        lms_runner=fake_lms,
    )
    assert skipped[0].status == "skipped_missing"
    assert [c[:2] for c, _ in lms_calls] == [["lms", "ls"]]


def test_summarize_qa_warnings_strict_structural_matching(
    tmp_path: Path, monkeypatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    findings = [
        QAFinding(
            chapter_id=4,
            finding_type=QAFindingType.STRUCTURAL,
            severity="warning",
            message='Unbalanced standard double quotes (") detected.',
        ),
        QAFinding(
            chapter_id=4,
            finding_type=QAFindingType.STRUCTURAL,
            severity="warning",
            message="Unbalanced curly double quotes (“ vs ”: difference is 1).",
        ),
        QAFinding(
            chapter_id=4,
            finding_type=QAFindingType.STRUCTURAL,
            severity="warning",
            message="Chapter translation is missing terminal punctuation (ends with 'a').",
        ),
        QAFinding(
            chapter_id=4,
            finding_type=QAFindingType.GLOSSARY,
            severity="warning",
            message="Note with quote and terminal punctuation keyword",
        ),
    ]
    fake_report = QAReport(
        schema_version=1,
        generated_at=datetime.now(UTC),
        summary={},
        findings=findings,
    )
    monkeypatch.setattr(
        "tools.local_benchmark.runner.run_qa_check", lambda _: fake_report
    )
    res = ModelBenchmarkResult(
        run_id="r-qa",
        model_key="m1",
        display_name="M1",
        lms_model_id="m1",
        adapter="general_novel",
        status="completed",
        started_at="2026-12-24T00:00:00Z",
        chapters=[ChapterBenchmarkRecord(chapter_id=4, attempt_1_passed=True)],
    )
    _summarize_model_result(res, ws_root=ws, glossary_before=0)
    assert res.curly_quote_warnings == 1
    assert res.terminal_punct_warnings == 1


@pytest.mark.parametrize(
    ("mutated_scores", "error_match"),
    [
        (
            {
                "A": {
                    "semantic_fidelity": 8,
                    "vietnamese_fluency": 8,
                    "xianxia_register": 8,
                    "pronoun_consistency": 8,
                    "grammar_typography": 8,
                }
            },
            "missing expected candidate",
        ),
        (
            {
                "A": {
                    "semantic_fidelity": 8,
                    "vietnamese_fluency": 8,
                    "xianxia_register": 8,
                    "pronoun_consistency": 8,
                    "grammar_typograhy": 8,
                },
                "B": {
                    "semantic_fidelity": 8,
                    "vietnamese_fluency": 8,
                    "xianxia_register": 8,
                    "pronoun_consistency": 8,
                    "grammar_typography": 8,
                },
            },
            "missing rubric key",
        ),
        (
            {
                "A": {
                    "semantic_fidelity": True,
                    "vietnamese_fluency": 8,
                    "xianxia_register": 8,
                    "pronoun_consistency": 8,
                    "grammar_typography": 8,
                },
                "B": {
                    "semantic_fidelity": 8,
                    "vietnamese_fluency": 8,
                    "xianxia_register": 8,
                    "pronoun_consistency": 8,
                    "grammar_typography": 8,
                },
            },
            "numeric",
        ),
        (
            {
                "A": {
                    "semantic_fidelity": 0,
                    "vietnamese_fluency": 8,
                    "xianxia_register": 8,
                    "pronoun_consistency": 8,
                    "grammar_typography": 8,
                },
                "B": {
                    "semantic_fidelity": 8,
                    "vietnamese_fluency": 8,
                    "xianxia_register": 8,
                    "pronoun_consistency": 8,
                    "grammar_typography": 8,
                },
            },
            "1..10",
        ),
        (
            {
                "A": {
                    "semantic_fidelity": 11,
                    "vietnamese_fluency": 8,
                    "xianxia_register": 8,
                    "pronoun_consistency": 8,
                    "grammar_typography": 8,
                },
                "B": {
                    "semantic_fidelity": 8,
                    "vietnamese_fluency": 8,
                    "xianxia_register": 8,
                    "pronoun_consistency": 8,
                    "grammar_typography": 8,
                },
            },
            "1..10",
        ),
    ],
)
def test_report_rejects_invalid_blind_scores(
    tmp_path: Path, mutated_scores: dict, error_match: str
) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    run_id = "r-bad-scores"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="m-alpha",
                display_name="Model Alpha",
                lms_model_id="m-alpha",
                adapter="general_novel",
            )
        ],
    )
    blind_dir = runs_root / run_id / "blind-judge"
    bundle_dir = blind_dir / "bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "judge-prompt.md").write_text("prompt", encoding="utf-8")
    (blind_dir / "blind-key.json").write_text(
        json.dumps({"seed": 1, "mapping": {"A": "agy_baseline", "B": "m-alpha"}}),
        encoding="utf-8",
    )

    # 1) run_blind_judge rejects invalid scores before writing blind-scores.json.
    stdout_log = tmp_path / "stdout.log"
    stderr_log = tmp_path / "stderr.log"
    stdout_log.write_text("", encoding="utf-8")
    stderr_log.write_text("", encoding="utf-8")
    now = datetime.now(UTC)

    class _BadJudgeRunner:
        def run_phase(self, **kwargs) -> HarnessRunResult:
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=stdout_log,
                stderr_path=stderr_log,
                data={"scores": mutated_scores},
            )

    with pytest.raises(ValueError, match=error_match):
        run_blind_judge(
            run_id=run_id,
            runs_root=runs_root,
            runner=_BadJudgeRunner(),  # type: ignore[arg-type]
        )
    assert not (blind_dir / "blind-scores.json").exists()

    # 2) generate_markdown_report also rejects invalid blind-scores.json on disk.
    (blind_dir / "blind-scores.json").write_text(
        json.dumps({"scores": mutated_scores}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match=error_match):
        generate_markdown_report(
            config=cfg,
            run_id=run_id,
            runs_root=runs_root,
            output_path=tmp_path / "bad.md",
        )
