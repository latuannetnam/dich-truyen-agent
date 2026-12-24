from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time as _time

import httpx
import pytest
import yaml

from dich_truyen_agent.storage import sha256_file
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
)
from tools.local_benchmark.runner import run_benchmark_suite, run_model_benchmark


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
    key_1 = json.loads((blind_dir_1 / "blind-key.json").read_text(encoding="utf-8"))
    blind_dir_2 = prepare_blind_judge_bundle(
        config=cfg, run_id="r2", runs_root=runs_root, seed=20261224
    )
    key_2 = json.loads((blind_dir_2 / "blind-key.json").read_text(encoding="utf-8"))
    assert key_1 == key_2
    assert set(key_1["mapping"].values()) == {"agy_baseline", "m-alpha"}
    assert (blind_dir_1 / "judge-prompt.md").is_file()
    assert (blind_dir_1 / "candidate_A.md").is_file()
    assert (blind_dir_1 / "candidate_B.md").is_file()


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
