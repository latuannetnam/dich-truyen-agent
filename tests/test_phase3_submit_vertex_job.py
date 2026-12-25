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


def test_bucket_lifecycle_and_cost_estimate_guard() -> None:
    lifecycle = build_bucket_lifecycle_json(delete_after_days=7)
    assert lifecycle["rule"][0]["action"]["type"] == "Delete"
    assert lifecycle["rule"][0]["condition"]["age"] == 7

    canary_cost = estimate_job_cost_usd(
        timeout_s=1800, boot_disk_gb=150, region="us-central1"
    )
    assert 0.1 < canary_cost["total_usd"] <= 0.80

    full_cost = estimate_job_cost_usd(
        timeout_s=9000, boot_disk_gb=150, region="us-central1"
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
        boot_disk_gb=150,
    )
    pool = spec["workerPoolSpecs"][0]
    assert pool["machineSpec"]["machineType"] == "a2-highgpu-1g"
    assert pool["machineSpec"]["acceleratorType"] == "NVIDIA_TESLA_A100"
    assert pool["machineSpec"]["acceleratorCount"] == 1
    assert pool["diskSpec"]["bootDiskType"] == "pd-ssd"
    assert pool["diskSpec"]["bootDiskSizeGb"] == 150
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
