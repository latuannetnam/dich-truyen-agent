from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult
from dich_truyen_agent.orchestrator.runners.llama_server import LocalCompletionResult
from tools.check_privacy_hygiene import scan_text
from tools.phase3_sft import REPO_ROOT
from tools.phase3_sft.eval_holdout_ab import (
    _compute_eval_prompt_hash,
    _run_pure_local_slice,
    _sanitize_for_markdown,
    build_baseline_cache_key,
    check_local_gpu_resources,
    evaluate_phase3_gates,
    main,
    run_tier1_blind_judge,
    select_winning_checkpoint,
    shuffle_three_way_labels,
)


def test_baseline_cache_key_is_deterministic_and_sensitive() -> None:
    k1 = build_baseline_cache_key(
        base_gguf_id="base-v1", prompt_hash="p1", snapshot_hashes={"a": "1"}
    )
    k2 = build_baseline_cache_key(
        base_gguf_id="base-v1", prompt_hash="p1", snapshot_hashes={"a": "1"}
    )
    k3 = build_baseline_cache_key(
        base_gguf_id="base-v1", prompt_hash="p2", snapshot_hashes={"a": "1"}
    )
    k4 = build_baseline_cache_key(
        base_gguf_id="base-v2", prompt_hash="p1", snapshot_hashes={"a": "1"}
    )
    k5 = build_baseline_cache_key(
        base_gguf_id="base-v1", prompt_hash="p1", snapshot_hashes={"a": "2"}
    )
    assert k1 == k2
    assert len({k1, k3, k4, k5}) == 4


def test_shuffle_three_way_labels_varies_by_chapter() -> None:
    m1 = shuffle_three_way_labels(book="kiem-lai", chapter_id=84, seed=20261225)
    m2 = shuffle_three_way_labels(book="kiem-lai", chapter_id=1077, seed=20261225)
    assert set(m1.keys()) == {"A", "B", "C"}
    assert set(m1.values()) == {"base", "sft", "agy_reference"}
    assert m1 == shuffle_three_way_labels(book="kiem-lai", chapter_id=84, seed=20261225)
    assert set(m2.values()) == {"base", "sft", "agy_reference"}
    # Across a small set of chapters, at least two distinct permutations appear.
    perms = {
        tuple(
            shuffle_three_way_labels(book="kiem-lai", chapter_id=c, seed=20261225)[k]
            for k in ("A", "B", "C")
        )
        for c in range(84, 96)
    }
    assert len(perms) >= 2


def test_select_winning_checkpoint_prefers_fewer_errors_and_escalations() -> None:
    best = select_winning_checkpoint(
        [
            {
                "name": "epoch1",
                "hard_errors": 0,
                "would_escalate_chunks": 1,
                "avg_decode_tok_s": 86.5,
                "mtp_accept_pct": 38.2,
            },
            {
                "name": "best",
                "hard_errors": 0,
                "would_escalate_chunks": 2,
                "avg_decode_tok_s": 87.1,
                "mtp_accept_pct": 37.9,
            },
        ]
    )
    assert best["name"] == "epoch1"
    with pytest.raises(ValueError):
        select_winning_checkpoint([])


def test_evaluate_phase3_gates_pass_and_close_decisions() -> None:
    close_res = evaluate_phase3_gates(
        base_score=6.4,
        sft_score=7.9,
        agy_score=8.8,
        hard_errors=0,
        avg_decode_tok_s=84.2,
        base_would_escalate=11,
        sft_would_escalate=6,
        tier2_chapter_escalated=0,
    )
    assert close_res["pass_gate"] is True
    assert close_res["close_phase3"] is True  # gap 0.9 <= 1.0
    assert close_res["next_action"] == "CLOSE_PHASE3"

    dpo_res = evaluate_phase3_gates(
        base_score=6.2,
        sft_score=7.4,
        agy_score=8.9,
        hard_errors=0,
        avg_decode_tok_s=83.0,
        base_would_escalate=11,
        sft_would_escalate=7,
        tier2_chapter_escalated=0,
    )
    assert dpo_res["pass_gate"] is True
    assert dpo_res["close_phase3"] is False  # gap 1.5 > 1.0 and score < 8.0
    assert dpo_res["next_action"] == "OPEN_STEP_33_DPO"

    fail_res = evaluate_phase3_gates(
        base_score=6.5,
        sft_score=7.2,
        agy_score=8.9,
        hard_errors=0,
        avg_decode_tok_s=82.0,
        base_would_escalate=10,
        sft_would_escalate=10,
        tier2_chapter_escalated=0,
    )
    assert fail_res["pass_gate"] is False
    assert fail_res["next_action"] == "ITERATE_SFT"

    escalated_res = evaluate_phase3_gates(
        base_score=6.0,
        sft_score=8.2,
        agy_score=8.8,
        hard_errors=0,
        avg_decode_tok_s=82.0,
        base_would_escalate=10,
        sft_would_escalate=2,
        tier2_chapter_escalated=1,
    )
    assert escalated_res["pass_gate"] is False

    pending_t2_res = evaluate_phase3_gates(
        base_score=6.4,
        sft_score=7.9,
        agy_score=8.8,
        hard_errors=0,
        avg_decode_tok_s=84.2,
        base_would_escalate=11,
        sft_would_escalate=6,
        tier2_chapter_escalated=None,
    )
    assert pending_t2_res["pass_gate"] is False
    assert pending_t2_res["close_phase3"] is False
    assert pending_t2_res["next_action"] == "RUN_TIER2_SMOKE"


def test_check_local_gpu_resources_pass_and_failures(tmp_path: Path) -> None:
    ok_res = check_local_gpu_resources(
        min_free_vram_mib=10000,
        min_free_ram_gib=20.0,
        min_free_disk_gib=10.0,
        check_path=tmp_path,
        nvidia_smi_runner=lambda: (
            0,
            "14200, 16384\n---APPS---\n1234, python.exe, 1500\n",
        ),
        ram_avail_gib_fn=lambda: 32.5,
        disk_free_gib_fn=lambda _p: 45.0,
    )
    assert ok_res["ok"] is True
    assert ok_res["free_vram_mib"] == 14200
    assert ok_res["free_ram_gib"] == 32.5
    assert ok_res["free_disk_gib"] == 45.0
    assert len(ok_res["gpu_processes"]) == 1
    assert ok_res["gpu_processes"][0]["pid"] == 1234
    assert ok_res["reasons"] == []

    vram_fail = check_local_gpu_resources(
        min_free_vram_mib=10000,
        min_free_ram_gib=20.0,
        min_free_disk_gib=10.0,
        check_path=tmp_path,
        nvidia_smi_runner=lambda: (0, "6400, 16384\n"),
        ram_avail_gib_fn=lambda: 32.0,
        disk_free_gib_fn=lambda _p: 45.0,
    )
    assert vram_fail["ok"] is False
    assert any("VRAM" in r for r in vram_fail["reasons"])

    ram_fail = check_local_gpu_resources(
        min_free_vram_mib=10000,
        min_free_ram_gib=20.0,
        min_free_disk_gib=10.0,
        check_path=tmp_path,
        nvidia_smi_runner=lambda: (0, "14000, 16384\n"),
        ram_avail_gib_fn=lambda: 12.2,
        disk_free_gib_fn=lambda _p: 45.0,
    )
    assert ram_fail["ok"] is False
    assert any("RAM" in r for r in ram_fail["reasons"])

    disk_fail = check_local_gpu_resources(
        min_free_vram_mib=10000,
        min_free_ram_gib=20.0,
        min_free_disk_gib=10.0,
        check_path=tmp_path,
        nvidia_smi_runner=lambda: (0, "14000, 16384\n"),
        ram_avail_gib_fn=lambda: 32.0,
        disk_free_gib_fn=lambda _p: 4.5,
    )
    assert disk_fail["ok"] is False
    assert any("disk" in r.lower() for r in disk_fail["reasons"])

    smi_err = check_local_gpu_resources(
        check_path=tmp_path,
        nvidia_smi_runner=lambda: (1, "nvidia-smi not found"),
        ram_avail_gib_fn=lambda: 32.0,
        disk_free_gib_fn=lambda _p: 45.0,
    )
    assert smi_err["ok"] is False
    assert any("nvidia-smi" in r for r in smi_err["reasons"])


@pytest.mark.parametrize(
    "argv",
    [
        [
            "screen-checkpoints",
            "--epoch1-lora",
            "e1.gguf",
            "--best-lora",
            "best.gguf",
        ],
        ["run-tier1", "--sft-lora", "sft.gguf"],
        ["run-tier2", "--sft-lora", "sft.gguf"],
    ],
)
def test_cli_exits_2_on_resource_guard_failure_without_starting_server(
    argv: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    guard_fail = {
        "ok": False,
        "free_vram_mib": 3200,
        "total_vram_mib": 16384,
        "free_ram_gib": 14.0,
        "free_disk_gib": 80.0,
        "gpu_processes": [
            {"pid": 999, "process_name": "other.exe", "used_memory_mib": 12000}
        ],
        "reasons": [
            "free VRAM 3200 MiB < 10000 MiB",
            "available RAM 14.0 GiB < 20.0 GiB",
        ],
    }
    with (
        patch(
            "tools.phase3_sft.eval_holdout_ab.check_local_gpu_resources",
            return_value=guard_fail,
        ),
        patch("tools.phase3_sft.eval_holdout_ab.LlamaServerManager") as mock_mgr,
        patch("tools.phase3_sft.eval_holdout_ab.subprocess.run") as mock_sub,
    ):
        rc = main(argv)

    assert rc == 2
    mock_mgr.assert_not_called()
    mock_sub.assert_not_called()
    err = capsys.readouterr().err
    assert "3200" in err
    assert "other.exe" in err
    assert "14.0" in err


def _make_fake_book(books_dir: Path, slug: str, chapter_id: int) -> Path:
    book_dir = books_dir / slug
    (book_dir / "raw").mkdir(parents=True, exist_ok=True)
    (book_dir / "translations").mkdir(parents=True, exist_ok=True)
    (book_dir / "checkpoints" / "glossary-snapshots").mkdir(parents=True, exist_ok=True)
    (book_dir / "reports").mkdir(parents=True, exist_ok=True)

    raw_name = f"chuong-{chapter_id:04d}.txt"
    tr_name = f"chuong-{chapter_id:04d}.md"
    (book_dir / "raw" / raw_name).write_text(
        "陈平安站在泥瓶巷口，抬头看着天空。" * 15, encoding="utf-8"
    )
    (book_dir / "translations" / tr_name).write_text(
        f"# Chương {chapter_id}: Thiếu niên\n\n"
        + ("Trần Bình An đứng ở đầu ngõ Nê Bình, ngẩng đầu nhìn bầu trời. " * 15),
        encoding="utf-8",
    )
    (book_dir / "chapters.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "chapters": [
                    {
                        "chapter_id": chapter_id,
                        "slug": f"chuong-{chapter_id:04d}",
                        "source_url": f"https://example.com/{chapter_id}.html",
                        "original_title": f"第{chapter_id}章",
                        "raw_filename": raw_name,
                        "translation_filename": tr_name,
                    }
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (book_dir / "style.yaml").write_text(
        yaml.safe_dump({"name": "tien_hiep", "tone": "archaic"}, allow_unicode=True),
        encoding="utf-8",
    )
    (book_dir / "checkpoints" / "glossary-snapshots" / "chapter-0050.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "terms": {
                    "陈平安": {
                        "translation": "Trần Bình An",
                        "category": "character",
                        "source": "manual",
                    }
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (book_dir / "reports" / "glossary-conflicts.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "conflicts": [
                    {
                        "chapter_id": 10,
                        "term": "陈平安",
                        "existing_translation": "Trần Bình An",
                        "existing_source": "manual",
                        "proposed_translation": "Trần Bình Án",
                        "proposed_source": "chapter_10_proposal",
                    }
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    return book_dir


def test_run_pure_local_slice_uses_real_kwargs_and_chapter_id(tmp_path: Path) -> None:
    books_dir = tmp_path / "books"
    _make_fake_book(books_dir, "kiem-lai", 84)
    out_dir = tmp_path / "eval_out"
    base_gguf = tmp_path / "base.gguf"
    mtp_gguf = tmp_path / "mtp.gguf"
    lora_gguf = tmp_path / "lora.gguf"
    llama_bin = tmp_path / "llama-server.exe"

    mgr_kwargs: dict[str, Any] = {}
    runner_kwargs: dict[str, Any] = {}
    verify_calls: list[dict[str, Any]] = []

    class FakeManager:
        def __init__(self, **kwargs: Any) -> None:
            mgr_kwargs.update(kwargs)

        def __enter__(self) -> FakeManager:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    class FakeRunner:
        def __init__(self, **kwargs: Any) -> None:
            runner_kwargs.update(kwargs)

        def translate_text(self, **kwargs: Any) -> LocalCompletionResult:
            return LocalCompletionResult(
                content=(
                    "# Chương 84: Thiếu niên\n\n"
                    + (
                        "Trần Bình An đứng ở đầu ngõ Nê Bình, ngẩng đầu nhìn bầu trời. "
                        * 15
                    )
                ),
                wall_seconds=1.2,
                decode_tok_per_s=85.0,
                draft_total=100,
                draft_accepted=38,
            )

        def repair_lines(
            self, **kwargs: Any
        ) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
            return [], LocalCompletionResult(content="{}", wall_seconds=0.1)

    from dich_truyen_agent.orchestrator.hybrid_quality import (
        verify_chunk_translation as real_verify,
    )

    def spy_verify(*args: Any, **kwargs: Any) -> Any:
        verify_calls.append(dict(kwargs))
        # Ensure rejected_aliases from glossary_conflicts.yaml were wired in!
        ctx = args[2]
        assert "Trần Bình Án" in ctx.terms["陈平安"].rejected_aliases
        return real_verify(*args, **kwargs)

    with (
        patch("tools.phase3_sft.eval_holdout_ab.LlamaServerManager", FakeManager),
        patch("tools.phase3_sft.eval_holdout_ab.LlamaServerRunner", FakeRunner),
        patch("tools.phase3_sft.eval_holdout_ab.verify_chunk_translation", spy_verify),
    ):
        summary = _run_pure_local_slice(
            books_dir=books_dir,
            slices=(
                {
                    "name": "kl_84",
                    "book": "kiem-lai",
                    "chapters": (84,),
                    "snapshot": "chapter-0050.yaml",
                },
            ),
            out_dir=out_dir,
            base_gguf=base_gguf,
            mtp_gguf=mtp_gguf,
            lora_gguf=lora_gguf,
            port=1239,
            llama_bin=llama_bin,
        )

    assert mgr_kwargs["llama_bin"] == str(llama_bin)
    assert mgr_kwargs["llama_model"] == str(base_gguf)
    assert mgr_kwargs["llama_mtp_model"] == str(mtp_gguf)
    assert mgr_kwargs["llama_lora"] == str(lora_gguf)
    assert "binary_path" not in mgr_kwargs
    assert "model_path" not in mgr_kwargs
    assert runner_kwargs["llama_model"] == str(base_gguf)
    assert "model_path" not in runner_kwargs
    assert verify_calls and verify_calls[0]["chapter_id"] == 84
    assert summary["hard_errors"] == 0
    assert summary["avg_decode_tok_s"] == 85.0
    assert summary["mtp_accept_pct"] == 38.0
    assert (out_dir / "kiem-lai-ch0084.txt").is_file()


def test_run_tier1_blind_judge_and_report_sanitization(tmp_path: Path) -> None:
    books_dir = tmp_path / "books"
    _make_fake_book(books_dir, "kiem-lai", 84)
    base_dir = tmp_path / "base"
    sft_dir = tmp_path / "sft"
    base_dir.mkdir()
    sft_dir.mkdir()
    (base_dir / "kiem-lai-ch0084.txt").write_text(
        "# Chương 84: Base\n\nBản dịch base.", encoding="utf-8"
    )
    (sft_dir / "kiem-lai-ch0084.txt").write_text(
        "# Chương 84: SFT\n\nBản dịch SFT mượt mà.", encoding="utf-8"
    )
    (base_dir / "summary.json").write_text(
        json.dumps(
            {
                "hard_errors": 0,
                "would_escalate_chunks": 10,
                "avg_decode_tok_s": 80.0,
                "mtp_accept_pct": 35.0,
            }
        ),
        encoding="utf-8",
    )
    (sft_dir / "summary.json").write_text(
        json.dumps(
            {
                "hard_errors": 0,
                "would_escalate_chunks": 5,
                "avg_decode_tok_s": 84.5,
                "mtp_accept_pct": 38.0,
            }
        ),
        encoding="utf-8",
    )

    label_map = shuffle_three_way_labels(book="kiem-lai", chapter_id=84, seed=20261225)
    blind_key_path = tmp_path / "blind_3way_key.json"
    blind_key_path.write_text(
        json.dumps({"kiem-lai:ch84": label_map}, indent=2), encoding="utf-8"
    )
    score_by_role = {
        "base": 6,
        "sft": 8,
        "agy_reference": 9,
    }
    captured_prompts: list[str] = []
    captured_workspaces: list[Path] = []

    class FakeAgyRunner:
        def run_phase(
            self,
            *,
            phase: str,
            workspace: Path,
            prompt: str,
            model: str | None = None,
            **kwargs: Any,
        ) -> HarnessRunResult:
            assert phase == "blind_judge"
            assert model == "gemini-4-neon-medium"
            captured_prompts.append(prompt)
            captured_workspaces.append(workspace)
            # Bundle directory must stay strictly anonymized and key-free.
            assert not (workspace / "blind_3way_key.json").exists()
            for lbl in ("A", "B", "C"):
                text = (workspace / f"candidate_{lbl}.md").read_text(encoding="utf-8")
                assert "agy_reference" not in text
            scores = {
                lbl: {
                    "semantic_fidelity": score_by_role[role],
                    "vietnamese_fluency": score_by_role[role],
                    "xianxia_register": score_by_role[role],
                    "pronoun_consistency": score_by_role[role],
                    "grammar_typography": score_by_role[role],
                    "comment": f"ok {lbl}",
                }
                for lbl, role in label_map.items()
            }
            stdout_path = workspace / "judge_stdout.log"
            stdout_path.write_text(
                "```json\n" + json.dumps({"scores": scores}) + "\n```\n",
                encoding="utf-8",
            )
            now = datetime.now(UTC)
            return HarnessRunResult(
                exit_code=0,
                timed_out=False,
                cancelled=False,
                started_at=now,
                ended_at=now,
                stdout_path=stdout_path,
                stderr_path=workspace / "judge_stderr.log",
                failure_detail=None,
                argv=["agy"],
                data={},
            )

    out_report = tmp_path / "phase3-sft-acceptance.md"
    result_pending = run_tier1_blind_judge(
        base_dir=base_dir,
        sft_dir=sft_dir,
        blind_key_path=blind_key_path,
        books_dir=books_dir,
        judge_model="gemini-4-neon-medium",
        out_report=out_report,
        judge_work_dir=tmp_path / "judge_work_pending",
        agy_runner=FakeAgyRunner(),
    )
    assert result_pending["gates"]["pass_gate"] is False
    assert result_pending["gates"]["close_phase3"] is False
    assert result_pending["gates"]["next_action"] == "RUN_TIER2_SMOKE"

    captured_prompts.clear()
    captured_workspaces.clear()
    result = run_tier1_blind_judge(
        base_dir=base_dir,
        sft_dir=sft_dir,
        blind_key_path=blind_key_path,
        books_dir=books_dir,
        judge_model="gemini-4-neon-medium",
        out_report=out_report,
        judge_work_dir=tmp_path / "judge_work",
        tier2_chapter_escalated=0,
        agy_runner=FakeAgyRunner(),
    )

    assert len(captured_prompts) == 1
    assert "blind_3way_key.json" not in captured_prompts[0]
    assert result["means"]["base"]["weighted"] == 6.0
    assert result["means"]["sft"]["weighted"] == 8.0
    assert result["means"]["agy_reference"]["weighted"] == 9.0
    assert result["gates"]["pass_gate"] is True
    assert result["gates"]["close_phase3"] is True
    assert out_report.is_file()
    report_text = out_report.read_text(encoding="utf-8")
    assert "CLOSE_PHASE3" in report_text
    assert scan_text(report_text, source="report.md", include_host_env=True) == []


def test_judge_tier1_cli_invokes_helper(tmp_path: Path) -> None:
    with patch(
        "tools.phase3_sft.eval_holdout_ab.run_tier1_blind_judge",
        return_value={"gates": {"next_action": "CLOSE_PHASE3"}, "ok": True},
    ) as mock_fn:
        rc = main(
            [
                "judge-tier1",
                "--base-dir",
                str(tmp_path / "b"),
                "--sft-dir",
                str(tmp_path / "s"),
                "--blind-key",
                str(tmp_path / "k.json"),
                "--out-report",
                str(tmp_path / "r.md"),
            ]
        )
    assert rc == 0
    assert mock_fn.called


def test_run_tier1_blind_judge_raises_on_nonzero_exit(tmp_path: Path) -> None:
    books_dir = tmp_path / "books"
    _make_fake_book(books_dir, "kiem-lai", 84)
    base_dir = tmp_path / "base"
    sft_dir = tmp_path / "sft"
    base_dir.mkdir()
    sft_dir.mkdir()
    (base_dir / "kiem-lai-ch0084.txt").write_text("base", encoding="utf-8")
    (sft_dir / "kiem-lai-ch0084.txt").write_text("sft", encoding="utf-8")
    (base_dir / "summary.json").write_text(
        json.dumps({"would_escalate_chunks": 5}), encoding="utf-8"
    )
    (sft_dir / "summary.json").write_text(
        json.dumps({"would_escalate_chunks": 2, "avg_decode_tok_s": 80.0}),
        encoding="utf-8",
    )
    blind_key_path = tmp_path / "blind_3way_key.json"
    blind_key_path.write_text(
        json.dumps(
            {"kiem-lai:ch84": shuffle_three_way_labels(book="kiem-lai", chapter_id=84)}
        ),
        encoding="utf-8",
    )

    class FailingAgyRunner:
        def run_phase(self, *, workspace: Path, **kwargs: Any) -> HarnessRunResult:
            now = datetime.now(UTC)
            return HarnessRunResult(
                exit_code=1,
                timed_out=False,
                cancelled=False,
                started_at=now,
                ended_at=now,
                stdout_path=workspace / "out.log",
                stderr_path=workspace / "err.log",
                failure_detail="quota paused",
                argv=["agy"],
                data={},
            )

    with pytest.raises(RuntimeError, match="quota paused"):
        run_tier1_blind_judge(
            base_dir=base_dir,
            sft_dir=sft_dir,
            blind_key_path=blind_key_path,
            books_dir=books_dir,
            out_report=tmp_path / "report.md",
            judge_work_dir=tmp_path / "judge_work",
            agy_runner=FailingAgyRunner(),
        )


def test_run_pure_local_slice_handles_missing_conflicts_file(tmp_path: Path) -> None:
    books_dir = tmp_path / "books"
    book_dir = _make_fake_book(books_dir, "kiem-lai", 84)
    (book_dir / "reports" / "glossary-conflicts.yaml").unlink()

    class FakeManager:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> FakeManager:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    class FakeRunner:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def translate_text(self, **kwargs: Any) -> LocalCompletionResult:
            return LocalCompletionResult(
                content=(
                    "# Chương 84: Thiếu niên\n\n"
                    + (
                        "Trần Bình An đứng ở đầu ngõ Nê Bình, ngẩng đầu nhìn bầu trời. "
                        * 15
                    )
                ),
                wall_seconds=1.0,
                decode_tok_per_s=82.0,
            )

    with (
        patch("tools.phase3_sft.eval_holdout_ab.LlamaServerManager", FakeManager),
        patch("tools.phase3_sft.eval_holdout_ab.LlamaServerRunner", FakeRunner),
    ):
        summary = _run_pure_local_slice(
            books_dir=books_dir,
            slices=(
                {
                    "name": "kl_84",
                    "book": "kiem-lai",
                    "chapters": (84,),
                    "snapshot": "chapter-0050.yaml",
                },
            ),
            out_dir=tmp_path / "eval_out",
            base_gguf=tmp_path / "base.gguf",
            mtp_gguf=None,
            lora_gguf=None,
            port=1239,
            llama_bin=tmp_path / "llama-server.exe",
        )
    assert summary["hard_errors"] == 0
    assert summary["avg_decode_tok_s"] == 82.0


def test_sanitize_for_markdown_handles_repo_root_and_case_variants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_profile = "\\".join(("C:", "Users", "DemoAcct"))
    monkeypatch.setenv("USERPROFILE", fake_profile)
    repo_win = str(REPO_ROOT).replace("/", "\\")
    sample = f"repo={repo_win}\\.tmp\\eval user={fake_profile.lower()}\\models"
    out = _sanitize_for_markdown(sample)
    assert "$PWD" in out
    assert "%USERPROFILE%" in out
    assert "demoacct" not in out.lower()
    assert repo_win.lower() not in out.lower()


def test_cli_skip_resource_check_bypasses_guard() -> None:
    with (
        patch(
            "tools.phase3_sft.eval_holdout_ab.check_local_gpu_resources"
        ) as mock_guard,
        patch(
            "tools.phase3_sft.eval_holdout_ab._run_pure_local_slice",
            return_value={
                "hard_errors": 0,
                "would_escalate_chunks": 0,
                "avg_decode_tok_s": 85.0,
                "mtp_accept_pct": 38.0,
                "chapters": [],
            },
        ),
    ):
        rc = main(
            [
                "screen-checkpoints",
                "--epoch1-lora",
                "e1.gguf",
                "--best-lora",
                "best.gguf",
                "--skip-resource-check",
            ]
        )
    assert rc == 0
    mock_guard.assert_not_called()


def test_run_pure_local_slice_passes_style_tone_and_postprocesses_chunks(
    tmp_path: Path,
) -> None:
    books_dir = tmp_path / "books"
    book_dir = _make_fake_book(books_dir, "kiem-lai", 84)
    # Remove style.yaml to confirm fallback tone is "archaic".
    (book_dir / "style.yaml").unlink()
    out_dir = tmp_path / "eval_out"
    verify_calls: list[dict[str, Any]] = []
    repair_called = {"flag": False}

    class FakeManager:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> FakeManager:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    class FakeRunner:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def translate_text(self, **kwargs: Any) -> LocalCompletionResult:
            # Includes mismatched header, CJK punctuation, straight quotes, and modern pronoun.
            return LocalCompletionResult(
                content=(
                    "# Chương 999: Thiếu niên\n\n"
                    'Trần Bình An nói: "Đi thôi，anh ấy không sợ。"\n\n'
                    + (
                        "Trần Bình An đứng ở đầu ngõ Nê Bình, ngẩng đầu nhìn bầu trời. "
                        * 15
                    )
                ),
                wall_seconds=1.0,
                decode_tok_per_s=84.0,
            )

        def repair_lines(
            self, **kwargs: Any
        ) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
            repair_called["flag"] = True
            return (
                [
                    {
                        "line": 3,
                        "text": 'Trần Bình An nói: "Đi thôi，hắn không sợ。"',
                    }
                ],
                LocalCompletionResult(content="{}", wall_seconds=0.1),
            )

    from dich_truyen_agent.orchestrator.hybrid_quality import (
        verify_chunk_translation as real_verify,
    )

    def spy_verify(*args: Any, **kwargs: Any) -> Any:
        verify_calls.append({"text": args[1], **kwargs})
        return real_verify(*args, **kwargs)

    with (
        patch("tools.phase3_sft.eval_holdout_ab.LlamaServerManager", FakeManager),
        patch("tools.phase3_sft.eval_holdout_ab.LlamaServerRunner", FakeRunner),
        patch("tools.phase3_sft.eval_holdout_ab.verify_chunk_translation", spy_verify),
    ):
        _run_pure_local_slice(
            books_dir=books_dir,
            slices=(
                {
                    "name": "kl_84",
                    "book": "kiem-lai",
                    "chapters": (84,),
                    "snapshot": "chapter-0050.yaml",
                },
            ),
            out_dir=out_dir,
            base_gguf=tmp_path / "base.gguf",
            mtp_gguf=None,
            lora_gguf=None,
            port=1239,
            llama_bin=tmp_path / "llama-server.exe",
        )

    assert len(verify_calls) == 2
    assert repair_called["flag"] is True
    assert all(call["style_tone"] == "archaic" for call in verify_calls)
    pre_text = verify_calls[0]["text"]
    assert pre_text.startswith("# Chương 84: Thiếu niên")
    assert "，" not in pre_text
    assert "。" not in pre_text
    assert "“" in pre_text and "”" in pre_text
    post_text = (out_dir / "kiem-lai-ch0084.txt").read_text(encoding="utf-8")
    assert "“Đi thôi, hắn không sợ.”" in post_text
    assert "，" not in post_text
    assert "。" not in post_text


def test_run_pure_local_slice_counts_malformed_repair_json_and_ignores_zero_decode(
    tmp_path: Path,
) -> None:
    books_dir = tmp_path / "books"
    _make_fake_book(books_dir, "kiem-lai", 84)
    out_dir = tmp_path / "eval_out"

    class FakeManager:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> FakeManager:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    class FakeRunner:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def translate_text(self, **kwargs: Any) -> LocalCompletionResult:
            # Modern pronoun triggers repair_lines.
            return LocalCompletionResult(
                content=(
                    "# Chương 84: Thiếu niên\n\n"
                    'Trần Bình An nói: "Anh ấy không sợ."\n\n'
                    + (
                        "Trần Bình An đứng ở đầu ngõ Nê Bình, ngẩng đầu nhìn bầu trời. "
                        * 15
                    )
                ),
                wall_seconds=1.0,
                decode_tok_per_s=80.0,
            )

        def repair_lines(
            self, **kwargs: Any
        ) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
            # Malformed JSON caught by LlamaServerRunner.repair_lines -> returns ([], res).
            # decode_tok_per_s=0.0 must be excluded from avg_decode_tok_s.
            return [], LocalCompletionResult(
                content="not valid json {{{",
                wall_seconds=0.2,
                decode_tok_per_s=0.0,
            )

    with (
        patch("tools.phase3_sft.eval_holdout_ab.LlamaServerManager", FakeManager),
        patch("tools.phase3_sft.eval_holdout_ab.LlamaServerRunner", FakeRunner),
    ):
        summary = _run_pure_local_slice(
            books_dir=books_dir,
            slices=(
                {
                    "name": "kl_84",
                    "book": "kiem-lai",
                    "chapters": (84,),
                    "snapshot": "chapter-0050.yaml",
                },
            ),
            out_dir=out_dir,
            base_gguf=tmp_path / "base.gguf",
            mtp_gguf=None,
            lora_gguf=None,
            port=1239,
            llama_bin=tmp_path / "llama-server.exe",
        )

    assert summary["repair_json_errors"] == 1
    assert summary["hard_errors"] >= 1
    assert summary["avg_decode_tok_s"] == 80.0
    disk_summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert disk_summary["repair_json_errors"] == 1


def test_eval_prompt_hash_tracks_llama_server_and_eval_script(tmp_path: Path) -> None:
    llama_file = tmp_path / "src/dich_truyen_agent/orchestrator/runners/llama_server.py"
    eval_file = tmp_path / "tools/phase3_sft/eval_holdout_ab.py"
    llama_file.parent.mkdir(parents=True, exist_ok=True)
    eval_file.parent.mkdir(parents=True, exist_ok=True)
    llama_file.write_text("v1", encoding="utf-8")
    eval_file.write_text("e1", encoding="utf-8")

    h0 = _compute_eval_prompt_hash(tmp_path)
    k0 = build_baseline_cache_key(
        base_gguf_id="base.gguf", prompt_hash=h0, snapshot_hashes={"s": "1"}
    )

    llama_file.write_text("v2", encoding="utf-8")
    h1 = _compute_eval_prompt_hash(tmp_path)
    k1 = build_baseline_cache_key(
        base_gguf_id="base.gguf", prompt_hash=h1, snapshot_hashes={"s": "1"}
    )
    assert k1 != k0

    eval_file.write_text("e2", encoding="utf-8")
    h2 = _compute_eval_prompt_hash(tmp_path)
    k2 = build_baseline_cache_key(
        base_gguf_id="base.gguf", prompt_hash=h2, snapshot_hashes={"s": "1"}
    )
    assert len({k0, k1, k2}) == 3
