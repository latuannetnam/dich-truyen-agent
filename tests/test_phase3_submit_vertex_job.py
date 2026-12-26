from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.phase3_sft.submit_vertex_job import (
    build_bucket_lifecycle_json,
    build_vertex_custom_job_spec,
    estimate_job_cost_usd,
    main,
)
from tools.phase3_sft.train_sft import compute_dynamic_full_timeout_s


def test_bucket_lifecycle_and_cost_estimate_guard() -> None:
    lifecycle = build_bucket_lifecycle_json(delete_after_days=7)
    assert lifecycle["rule"][0]["action"]["type"] == "Delete"
    assert lifecycle["rule"][0]["condition"]["age"] == 7

    canary_cost = estimate_job_cost_usd(
        timeout_s=1800, boot_disk_gb=200, region="us-central1"
    )
    assert 0.1 < canary_cost["total_usd"] <= 0.80

    full_cost = estimate_job_cost_usd(
        timeout_s=9000, boot_disk_gb=200, region="us-central1"
    )
    assert full_cost["total_usd"] <= 4.50


def test_vertex_custom_job_spec_uses_spot_pd_ssd_and_hard_timeout() -> None:
    spec = build_vertex_custom_job_spec(
        display_name="phase3-canary-r1",
        image_uri="us-central1-docker.pkg.dev/demo/phase3-sft/unsloth-gemma4:v1",
        bucket_uri="gs://demo-bucket",
        run_id="r1",
        mode="canary",
        timeout_s=1800,
        rank=64,
        max_seq_length=8192,
        boot_disk_gb=200,
    )
    assert "displayName" not in spec
    pool = spec["workerPoolSpecs"][0]
    assert pool["machineSpec"]["machineType"] == "a2-highgpu-1g"
    assert pool["machineSpec"]["acceleratorType"] == "NVIDIA_TESLA_A100"
    assert pool["machineSpec"]["acceleratorCount"] == 1
    assert pool["diskSpec"]["bootDiskType"] == "pd-ssd"
    assert pool["diskSpec"]["bootDiskSizeGb"] == 200
    assert spec["scheduling"]["strategy"] == "SPOT"
    assert spec["scheduling"]["timeout"] == "1800s"


def test_submit_full_requires_canary_report_and_respects_usd_cap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []

    def fake_runner(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls.append(cmd)
        return 0, "", ""

    rc = main(
        [
            "--submit",
            "--mode",
            "full",
            "--project",
            "demo-proj",
            "--region",
            "us-central1",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run01",
            "--canary-report",
            str(tmp_path / "missing.json"),
            "--yes",
        ],
        cmd_runner=fake_runner,
    )
    assert rc == 2
    assert "canary_report" in capsys.readouterr().err

    canary_report = tmp_path / "canary_report.json"
    canary_report.write_text(
        json.dumps(
            {
                "passed": True,
                "chosen": {"rank": 64, "max_seq_length": 8192, "peak_vram_gib": 32.1},
                "sec_per_step": 18.0,
            }
        ),
        encoding="utf-8",
    )
    rc_cap = main(
        [
            "--submit",
            "--mode",
            "canary",
            "--project",
            "demo-proj",
            "--region",
            "us-central1",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run01",
            "--max-usd-cap",
            "0.10",
            "--yes",
        ],
        cmd_runner=fake_runner,
    )
    assert rc_cap == 2
    assert calls == []


@pytest.mark.parametrize(
    "flag",
    [
        "--ensure-bucket",
        "--stage-model",
        "--submit",
        "--pull-and-convert",
        "--cleanup-cloud",
    ],
)
def test_gcs_commands_require_non_empty_bucket(
    flag: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GCP_BUCKET_URI", raising=False)
    calls: list[list[str]] = []

    def fake_runner(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls.append(cmd)
        return 0, "", ""

    rc = main(
        [flag, "--project", "demo-proj", "--bucket", "   ", "--yes"],
        cmd_runner=fake_runner,
    )
    assert rc == 2
    assert "bucket" in capsys.readouterr().err.lower()
    assert calls == []


def test_build_image_tolerates_already_exists_and_fails_on_other_repo_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls_ok: list[list[str]] = []

    def fake_already_exists(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls_ok.append(cmd)
        if cmd[:4] == ["gcloud", "artifacts", "repositories", "create"]:
            return (
                1,
                "",
                "ERROR: (gcloud.artifacts.repositories.create) ALREADY_EXISTS: the repository already exists",
            )
        return 0, "", ""

    rc_ok = main(
        ["--build-image", "--project", "demo-proj", "--region", "us-central1"],
        cmd_runner=fake_already_exists,
    )
    assert rc_ok == 0
    assert len(calls_ok) == 2
    assert calls_ok[1][:3] == ["gcloud", "builds", "submit"]

    calls_err: list[list[str]] = []

    def fake_permission_denied(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls_err.append(cmd)
        if cmd[:4] == ["gcloud", "artifacts", "repositories", "create"]:
            return 1, "", "ERROR: PERMISSION_DENIED: missing Artifact Registry Admin"
        return 0, "", ""

    rc_err = main(
        ["--build-image", "--project", "demo-proj", "--region", "us-central1"],
        cmd_runner=fake_permission_denied,
    )
    assert rc_err == 1
    assert len(calls_err) == 1
    assert "PERMISSION_DENIED" in capsys.readouterr().err


def test_submit_full_happy_path_uses_dynamic_timeout_and_custom_job_spec(
    tmp_path: Path,
) -> None:
    canary_report = tmp_path / "canary_report.json"
    canary_report.write_text(
        json.dumps(
            {
                "passed": True,
                "chosen": {"rank": 32, "max_seq_length": 4096, "peak_vram_gib": 29.4},
                "sec_per_step": 10.0,
            }
        ),
        encoding="utf-8",
    )
    calls: list[list[str]] = []
    captured_spec: dict[str, object] = {}

    def fake_runner(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls.append(cmd)
        for arg in cmd:
            if arg.startswith("--config="):
                cfg_path = Path(arg.removeprefix("--config="))
                captured_spec.update(json.loads(cfg_path.read_text(encoding="utf-8")))
        return 0, "job-created", ""

    rc = main(
        [
            "--submit",
            "--mode",
            "full",
            "--project",
            "demo-proj",
            "--region",
            "us-central1",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run01",
            "--dataset-dir",
            str(tmp_path),
            "--canary-report",
            str(canary_report),
            "--total-steps",
            "200",
            "--yes",
        ],
        cmd_runner=fake_runner,
    )
    assert rc == 0
    assert len(calls) == 2
    assert calls[0][:3] == ["gcloud", "storage", "cp"]
    assert calls[1][:4] == ["gcloud", "ai", "custom-jobs", "create"]
    assert "--display-name=phase3-full-run01" in calls[1]
    assert "displayName" not in captured_spec
    expected_timeout = compute_dynamic_full_timeout_s(10.0, 200)
    assert captured_spec["scheduling"] == {
        "strategy": "SPOT",
        "timeout": f"{expected_timeout}s",
    }
    container_args = captured_spec["workerPoolSpecs"][0]["containerSpec"]["args"]
    assert container_args[container_args.index("--rank") + 1] == "32"
    assert container_args[container_args.index("--max-seq-length") + 1] == "4096"


@pytest.mark.parametrize(
    "payload",
    [
        "{not-json",
        "[]",
        json.dumps(
            {
                "passed": "false",
                "chosen": {"rank": 64, "max_seq_length": 8192},
                "sec_per_step": 10.0,
            }
        ),
        json.dumps(
            {
                "passed": False,
                "chosen": {"rank": 64, "max_seq_length": 8192},
                "sec_per_step": 10.0,
            }
        ),
        json.dumps(
            {
                "passed": 1,
                "chosen": {"rank": 64, "max_seq_length": 8192},
                "sec_per_step": 10.0,
            }
        ),
        json.dumps({"passed": True, "sec_per_step": 10.0}),
        json.dumps(
            {
                "passed": True,
                "chosen": {"rank": True, "max_seq_length": 8192},
                "sec_per_step": 10.0,
            }
        ),
        json.dumps(
            {
                "passed": True,
                "chosen": {"rank": 0, "max_seq_length": 8192},
                "sec_per_step": 10.0,
            }
        ),
        json.dumps(
            {
                "passed": True,
                "chosen": {"rank": 64, "max_seq_length": -1},
                "sec_per_step": 10.0,
            }
        ),
        json.dumps(
            {
                "passed": True,
                "chosen": {"rank": 64, "max_seq_length": 8192},
                "sec_per_step": 0,
            }
        ),
        json.dumps(
            {
                "passed": True,
                "chosen": {"rank": 64, "max_seq_length": 8192},
                "sec_per_step": True,
            }
        ),
        '{"passed": true, "chosen": {"rank": 64, "max_seq_length": 8192}, "sec_per_step": NaN}',
        json.dumps(
            {
                "passed": True,
                "chosen": {"rank": 64, "max_seq_length": 8192},
                "sec_per_step": "10.0",
            }
        ),
    ],
)
def test_submit_full_rejects_invalid_canary_report(
    payload: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / "canary_report.json"
    report.write_text(payload, encoding="utf-8")
    calls: list[list[str]] = []

    def fake_runner(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls.append(cmd)
        return 0, "", ""

    rc = main(
        [
            "--submit",
            "--mode",
            "full",
            "--project",
            "demo-proj",
            "--region",
            "us-central1",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run01",
            "--canary-report",
            str(report),
            "--yes",
        ],
        cmd_runner=fake_runner,
    )
    assert rc == 2
    assert "canary_report" in capsys.readouterr().err
    assert calls == []


def test_pull_and_convert_returns_1_when_no_adapters_converted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import tools.phase3_sft.submit_vertex_job as mod

    monkeypatch.setattr(mod, "DEFAULT_DATASET_DIR", tmp_path)
    calls: list[list[str]] = []

    def fake_fail_download(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls.append(cmd)
        return 1, "", "NOT_FOUND"

    rc = main(
        [
            "--pull-and-convert",
            "--mode",
            "full",
            "--project",
            "demo-proj",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run-missing",
            "--out-dir",
            str(tmp_path / "out"),
            "--base-gguf",
            str(tmp_path / "base.gguf"),
        ],
        cmd_runner=fake_fail_download,
    )
    assert rc == 1
    assert len(calls) == 2
    assert "no adapters" in capsys.readouterr().err.lower()

    # Also returns 1 if download succeeds but expected adapter files are missing.
    rc_empty = main(
        [
            "--pull-and-convert",
            "--mode",
            "full",
            "--project",
            "demo-proj",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run-empty",
            "--out-dir",
            str(tmp_path / "out"),
            "--base-gguf",
            str(tmp_path / "base.gguf"),
        ],
        cmd_runner=lambda cmd, *, input_text=None: (0, "", ""),
    )
    assert rc_empty == 1


@pytest.mark.parametrize("cap_value", ["nan", "inf", "-inf", "0", "-1"])
def test_submit_rejects_non_finite_or_non_positive_usd_cap(
    cap_value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []

    def fake_runner(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls.append(cmd)
        return 0, "", ""

    rc = main(
        [
            "--submit",
            "--mode",
            "canary",
            "--project",
            "demo-proj",
            "--region",
            "us-central1",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run01",
            f"--max-usd-cap={cap_value}",
            "--yes",
        ],
        cmd_runner=fake_runner,
    )
    assert rc == 2
    assert "max-usd-cap" in capsys.readouterr().err.lower()
    assert calls == []


@pytest.mark.parametrize(
    "bad_bucket",
    ["demo-bucket", "https://storage.googleapis.com/demo", "gs://", "gs:///prefix"],
)
def test_gcs_commands_reject_invalid_bucket_uri(
    bad_bucket: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GCP_BUCKET_URI", raising=False)
    calls: list[list[str]] = []

    def fake_runner(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls.append(cmd)
        return 0, "", ""

    rc = main(
        ["--ensure-bucket", "--project", "demo-proj", "--bucket", bad_bucket],
        cmd_runner=fake_runner,
    )
    assert rc == 2
    assert "gs://" in capsys.readouterr().err
    assert calls == []


def test_submit_eof_on_confirmation_returns_exit_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []

    def fake_input(_prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", fake_input)
    rc = main(
        [
            "--submit",
            "--mode",
            "canary",
            "--project",
            "demo-proj",
            "--region",
            "us-central1",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run01",
        ],
        cmd_runner=lambda cmd, *, input_text=None: calls.append(cmd) or (0, "", ""),
    )
    assert rc == 2
    assert "aborted" in capsys.readouterr().err.lower()
    assert calls == []


def test_pull_and_convert_canary_fetches_report_and_probe_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tools.phase3_sft.submit_vertex_job as mod

    monkeypatch.setattr(mod, "DEFAULT_DATASET_DIR", tmp_path)
    out_dir = tmp_path / "out"
    base_gguf = tmp_path / "base.gguf"
    calls: list[list[str]] = []
    converted_args: list[dict[str, object]] = []

    def fake_runner(
        cmd: list[str], *, input_text: str | None = None
    ) -> tuple[int, str, str]:
        calls.append(cmd)
        src = cmd[-2]
        dst = Path(cmd[-1])
        if src.endswith("/outputs/canary/canary_report.json"):
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(
                json.dumps(
                    {
                        "passed": True,
                        "chosen": {"rank": 64, "max_seq_length": 8192},
                        "sec_per_step": 12.0,
                    }
                ),
                encoding="utf-8",
            )
            return 0, "", ""
        if src.endswith("/outputs/canary/probe_r64_8192/best_adapter"):
            best_dir = dst / "best_adapter"
            best_dir.mkdir(parents=True, exist_ok=True)
            (best_dir / "adapter_config.json").write_text(
                json.dumps({"r": 64, "lora_alpha": 64}), encoding="utf-8"
            )
            (best_dir / "adapter_model.safetensors").write_bytes(b"fake")
            return 0, "", ""
        return 1, "", f"unexpected source: {src}"

    def fake_convert(**kwargs: object) -> None:
        converted_args.append(kwargs)

    monkeypatch.setattr(mod, "convert_peft_to_gguf_lora", fake_convert)

    rc = main(
        [
            "--pull-and-convert",
            "--mode",
            "canary",
            "--project",
            "demo-proj",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "c01",
            "--out-dir",
            str(out_dir),
            "--base-gguf",
            str(base_gguf),
        ],
        cmd_runner=fake_runner,
    )
    assert rc == 0
    assert len(calls) == 2
    assert calls[0][-2].endswith("/phase3_sft/c01/outputs/canary/canary_report.json")
    assert calls[1][-2].endswith(
        "/phase3_sft/c01/outputs/canary/probe_r64_8192/best_adapter"
    )
    assert len(converted_args) == 1
    assert converted_args[0]["out_path"] == (
        out_dir / "gemma-4-26B-A4B-tien-hiep-sft-c01-canary.lora.gguf"
    )


def test_cleanup_cloud_only_removes_staged_model_when_flagged() -> None:
    calls_default: list[list[str]] = []
    rc1 = main(
        [
            "--cleanup-cloud",
            "--project",
            "demo-proj",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "r01",
        ],
        cmd_runner=lambda cmd, *, input_text=None: (
            calls_default.append(cmd) or (0, "", "")
        ),
    )
    assert rc1 == 0
    assert len(calls_default) == 2

    calls_with_model: list[list[str]] = []
    rc2 = main(
        [
            "--cleanup-cloud",
            "--include-staged-model",
            "--project",
            "demo-proj",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "r01",
        ],
        cmd_runner=lambda cmd, *, input_text=None: (
            calls_with_model.append(cmd) or (0, "", "")
        ),
    )
    assert rc2 == 0
    assert len(calls_with_model) == 3
    assert calls_with_model[2][-1].startswith("gs://demo-bucket/models/")
