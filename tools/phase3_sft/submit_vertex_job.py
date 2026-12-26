from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools.convert_gemma4_lora import convert_peft_to_gguf_lora  # noqa: E402
from tools.phase3_sft import (  # noqa: E402
    CANARY_MAX_USD_CAP,
    CANARY_TIMEOUT_S,
    DEFAULT_AR_REPO,
    DEFAULT_BASE_MODEL_HF,
    DEFAULT_BOOT_DISK_GB,
    DEFAULT_DATASET_DIR,
    DEFAULT_IMAGE_NAME,
    DEFAULT_IMAGE_TAG,
    DEFAULT_MODEL_GCS_SUBPATH,
    DEFAULT_REGION,
    FULL_MAX_USD_CAP,
    REPO_ROOT,
)
from tools.phase3_sft.train_sft import compute_dynamic_full_timeout_s  # noqa: E402

REQUIRED_APIS: tuple[str, ...] = (
    "cloudbuild.googleapis.com",
    "artifactregistry.googleapis.com",
    "aiplatform.googleapis.com",
    "storage.googleapis.com",
)
# Conservative worst-case Spot rates (USD/hour) per region for cost ceiling enforcement.
SPOT_A100_40GB_USD_PER_HR: dict[str, float] = {
    "us-central1": 1.40,
    "europe-west4": 1.55,
    "asia-southeast1": 1.75,
}
PD_SSD_USD_PER_GB_HR = 0.17 / 730.0

CmdRunner = Callable[..., tuple[int, str, str]]


def _default_cmd_runner(
    cmd: list[str], *, input_text: str | None = None
) -> tuple[int, str, str]:
    resolved = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]] if cmd else cmd
    proc = subprocess.run(
        resolved,
        input=input_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def build_bucket_lifecycle_json(*, delete_after_days: int = 7) -> dict[str, Any]:
    """Return GCS lifecycle policy JSON deleting temporary objects after N days."""
    return {
        "rule": [
            {
                "action": {"type": "Delete"},
                "condition": {"age": int(delete_after_days)},
            }
        ]
    }


def estimate_job_cost_usd(
    *,
    timeout_s: int,
    boot_disk_gb: int = DEFAULT_BOOT_DISK_GB,
    region: str = DEFAULT_REGION,
) -> dict[str, float]:
    """Estimate upper-bound USD cost for a Spot A100 40GB job including boot pd-ssd."""
    hours = max(0.0, float(timeout_s) / 3600.0)
    gpu_rate = SPOT_A100_40GB_USD_PER_HR.get(region, 1.75)
    gpu_usd = hours * gpu_rate
    disk_usd = hours * boot_disk_gb * PD_SSD_USD_PER_GB_HR
    return {
        "hours_cap": round(hours, 2),
        "gpu_usd": round(gpu_usd, 2),
        "disk_usd": round(disk_usd, 2),
        "total_usd": round(gpu_usd + disk_usd, 2),
    }


def _gcs_to_fuse_path(uri: str) -> str:
    return "/gcs/" + uri.removeprefix("gs://").rstrip("/")


def build_vertex_custom_job_spec(
    *,
    display_name: str,
    image_uri: str,
    bucket_uri: str,
    run_id: str,
    mode: str,
    timeout_s: int,
    rank: int,
    max_seq_length: int,
    boot_disk_gb: int = DEFAULT_BOOT_DISK_GB,
    model_gcs_subpath: str = DEFAULT_MODEL_GCS_SUBPATH,
) -> dict[str, Any]:
    """Build Vertex AI CustomJobSpec JSON pinned to a2-highgpu-1g SPOT + pd-ssd.

    `display_name` is accepted for call-site compatibility but intentionally excluded
    from the returned CustomJobSpec because gcloud receives it via --display-name.
    """
    del display_name
    run_fuse = _gcs_to_fuse_path(f"{bucket_uri.rstrip('/')}/phase3_sft/{run_id}")
    model_fuse = _gcs_to_fuse_path(f"{bucket_uri.rstrip('/')}/{model_gcs_subpath}")
    args = [
        "--mode",
        mode,
        "--model-source",
        model_fuse,
        "--train-jsonl",
        f"{run_fuse}/data/train.jsonl",
        "--val-jsonl",
        f"{run_fuse}/data/val.jsonl",
        "--output-dir",
        f"{run_fuse}/outputs/{mode}",
        "--rank",
        str(rank),
        "--max-seq-length",
        str(max_seq_length),
    ]
    return {
        "scheduling": {
            "strategy": "SPOT",
            "timeout": f"{int(timeout_s)}s",
        },
        "workerPoolSpecs": [
            {
                "machineSpec": {
                    "machineType": "a2-highgpu-1g",
                    "acceleratorType": "NVIDIA_TESLA_A100",
                    "acceleratorCount": 1,
                },
                "replicaCount": 1,
                "diskSpec": {
                    "bootDiskType": "pd-ssd",
                    "bootDiskSizeGb": int(boot_disk_gb),
                },
                "containerSpec": {
                    "imageUri": image_uri,
                    "args": args,
                },
            }
        ],
    }


def _resolve_image_uri(project: str, region: str, ar_repo: str) -> str:
    return f"{region}-docker.pkg.dev/{project}/{ar_repo}/{DEFAULT_IMAGE_NAME}:{DEFAULT_IMAGE_TAG}"


def _require_bucket(bucket: str) -> str | None:
    cleaned = bucket.strip()
    if not cleaned:
        print("Missing --bucket or GCP_BUCKET_URI env var.", file=sys.stderr)
        return None
    if not cleaned.startswith("gs://"):
        print(
            f"Invalid --bucket {cleaned!r}: expected gs://<bucket-name> URI.",
            file=sys.stderr,
        )
        return None
    bucket_name = cleaned.removeprefix("gs://").split("/", 1)[0]
    if not bucket_name:
        print(
            f"Invalid --bucket {cleaned!r}: bucket name cannot be empty.",
            file=sys.stderr,
        )
        return None
    return cleaned


def _read_canary_rank_seq(path: Path) -> tuple[int, int] | None:
    try:
        cr = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Failed reading canary_report JSON at {path}: {exc}", file=sys.stderr)
        return None
    if not isinstance(cr, dict):
        print(f"canary_report JSON at {path} must be an object.", file=sys.stderr)
        return None
    chosen = cr.get("chosen")
    if not isinstance(chosen, dict):
        print(
            f"canary_report.chosen at {path} must be an object.",
            file=sys.stderr,
        )
        return None
    rank = chosen.get("rank")
    max_seq = chosen.get("max_seq_length")
    if not _is_positive_int(rank) or not _is_positive_int(max_seq):
        print(
            f"canary_report.chosen at {path} requires positive integer rank and max_seq_length.",
            file=sys.stderr,
        )
        return None
    return rank, max_seq


def _is_already_exists_error(stdout: str, stderr: str) -> bool:
    combined = f"{stdout}\n{stderr}".lower()
    return "already_exists" in combined or "already exists" in combined


def _is_positive_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val > 0


def _validate_canary_report(path: Path | None) -> tuple[int, int, float] | None:
    if path is None or not path.is_file():
        print(
            "Refusing --mode full: valid canary_report JSON is required (--canary-report).",
            file=sys.stderr,
        )
        return None
    try:
        cr = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(
            f"Refusing --mode full: failed reading canary_report JSON: {exc}",
            file=sys.stderr,
        )
        return None
    if not isinstance(cr, dict):
        print(
            "Refusing --mode full: canary_report JSON must be an object.",
            file=sys.stderr,
        )
        return None
    if cr.get("passed") is not True:
        print(
            "Refusing --mode full: canary_report.passed must be boolean true.",
            file=sys.stderr,
        )
        return None
    chosen = cr.get("chosen")
    if not isinstance(chosen, dict):
        print(
            "Refusing --mode full: canary_report.chosen must be an object.",
            file=sys.stderr,
        )
        return None
    rank = chosen.get("rank")
    max_seq = chosen.get("max_seq_length")
    if not _is_positive_int(rank) or not _is_positive_int(max_seq):
        print(
            "Refusing --mode full: canary_report.chosen requires positive integer rank and max_seq_length.",
            file=sys.stderr,
        )
        return None
    sec_per_step = cr.get("sec_per_step")
    if (
        not isinstance(sec_per_step, (int, float))
        or isinstance(sec_per_step, bool)
        or not math.isfinite(float(sec_per_step))
        or float(sec_per_step) <= 0.0
    ):
        print(
            "Refusing --mode full: canary_report.sec_per_step must be a finite positive number.",
            file=sys.stderr,
        )
        return None
    return rank, max_seq, float(sec_per_step)


def _run_preflight(project: str, cmd_runner: CmdRunner) -> int:
    rc, out, err = cmd_runner(
        [
            "gcloud",
            "services",
            "list",
            "--enabled",
            f"--project={project}",
            "--format=value(config.name)",
        ]
    )
    if rc != 0:
        print(f"Preflight failed listing APIs: {err}", file=sys.stderr)
        return 1
    enabled = {ln.strip() for ln in out.splitlines() if ln.strip()}
    missing = [api for api in REQUIRED_APIS if api not in enabled]
    if missing:
        print(
            f"Missing required GCP APIs: {', '.join(missing)}. "
            f"Enable with: gcloud services enable {' '.join(missing)} --project={project}",
            file=sys.stderr,
        )
        return 2
    print("Preflight OK: all required APIs enabled.")
    return 0


def _ensure_bucket(
    project: str, region: str, bucket_uri: str, cmd_runner: CmdRunner
) -> int:
    rc, _out, _err = cmd_runner(
        ["gcloud", "storage", "buckets", "describe", bucket_uri]
    )
    if rc != 0:
        rc_mk, _o, e = cmd_runner(
            [
                "gcloud",
                "storage",
                "buckets",
                "create",
                bucket_uri,
                f"--project={project}",
                f"--location={region}",
            ]
        )
        if rc_mk != 0:
            print(f"Failed creating bucket {bucket_uri}: {e}", file=sys.stderr)
            return 1
    with tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8"
    ) as fh:
        json.dump(build_bucket_lifecycle_json(delete_after_days=7), fh)
        lc_path = Path(fh.name)
    try:
        rc_lc, _o, e = cmd_runner(
            [
                "gcloud",
                "storage",
                "buckets",
                "update",
                bucket_uri,
                f"--lifecycle-file={lc_path}",
            ]
        )
    finally:
        lc_path.unlink(missing_ok=True)
    if rc_lc != 0:
        print(f"Failed setting 7-day lifecycle on {bucket_uri}: {e}", file=sys.stderr)
        return 1
    print(f"Bucket ready with 7-day Delete lifecycle: {bucket_uri}")
    return 0


def main(
    argv: Sequence[str] | None = None, *, cmd_runner: CmdRunner = _default_cmd_runner
) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.phase3_sft.submit_vertex_job"
    )
    parser.add_argument("--project", default=os.environ.get("GCP_PROJECT_ID", ""))
    parser.add_argument(
        "--region", default=os.environ.get("GCP_REGION", DEFAULT_REGION)
    )
    parser.add_argument("--bucket", default=os.environ.get("GCP_BUCKET_URI", ""))
    parser.add_argument(
        "--ar-repo", default=os.environ.get("GCP_AR_REPO", DEFAULT_AR_REPO)
    )
    parser.add_argument("--run-id", default="sft-v1")
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--canary-report", type=Path, default=None)
    parser.add_argument("--total-steps", type=int, default=230)
    parser.add_argument("--max-usd-cap", type=float, default=None)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--base-gguf", type=Path, default=None)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--ensure-bucket", action="store_true")
    parser.add_argument("--build-image", action="store_true")
    parser.add_argument("--stage-model", action="store_true")
    parser.add_argument("--submit", action="store_true")
    parser.add_argument("--mode", choices=("canary", "full"), default="canary")
    parser.add_argument("--pull-and-convert", action="store_true")
    parser.add_argument("--cleanup-cloud", action="store_true")
    parser.add_argument("--include-staged-model", action="store_true")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)

    if not args.project.strip():
        print("Missing --project or GCP_PROJECT_ID env var.", file=sys.stderr)
        return 2
    project = args.project.strip()
    image_uri = _resolve_image_uri(project, args.region, args.ar_repo)

    if args.preflight:
        return _run_preflight(project, cmd_runner)
    if args.ensure_bucket:
        bucket = _require_bucket(args.bucket)
        if bucket is None:
            return 2
        return _ensure_bucket(project, args.region, bucket, cmd_runner)
    if args.build_image:
        rc_ar, out_ar, err_ar = cmd_runner(
            [
                "gcloud",
                "artifacts",
                "repositories",
                "create",
                args.ar_repo,
                "--repository-format=docker",
                f"--location={args.region}",
                f"--project={project}",
            ]
        )
        if rc_ar != 0 and not _is_already_exists_error(out_ar, err_ar):
            print(
                f"Failed creating Artifact Registry repo {args.ar_repo}: {err_ar}",
                file=sys.stderr,
            )
            return 1
        rc, _o, e = cmd_runner(
            [
                "gcloud",
                "builds",
                "submit",
                str(REPO_ROOT),
                f"--project={project}",
                f"--region={args.region}",
                f"--config={REPO_ROOT / 'tools/phase3_sft/docker/cloudbuild_image.yaml'}",
                f"--substitutions=_IMAGE_URI={image_uri}",
            ]
        )
        if rc != 0:
            print(f"Cloud Build image failed: {e}", file=sys.stderr)
            return 1
        return 0
    if args.stage_model:
        bucket = _require_bucket(args.bucket)
        if bucket is None:
            return 2
        model_gcs = f"{bucket.rstrip('/')}/{DEFAULT_MODEL_GCS_SUBPATH}"
        rc, _o, e = cmd_runner(
            [
                "gcloud",
                "builds",
                "submit",
                "--no-source",
                f"--project={project}",
                f"--region={args.region}",
                f"--config={REPO_ROOT / 'tools/phase3_sft/docker/cloudbuild_stage_model.yaml'}",
                f"--substitutions=_HF_REPO={DEFAULT_BASE_MODEL_HF},_GCS_MODEL_URI={model_gcs}",
            ]
        )
        if rc != 0:
            print(f"CPU model staging failed: {e}", file=sys.stderr)
            return 1
        return 0
    if args.submit:
        bucket = _require_bucket(args.bucket)
        if bucket is None:
            return 2
        cap = args.max_usd_cap
        if cap is None:
            cap = CANARY_MAX_USD_CAP if args.mode == "canary" else FULL_MAX_USD_CAP
        if args.mode == "full":
            validated = _validate_canary_report(args.canary_report)
            if validated is None:
                return 2
            rank, max_seq, sec_per_step = validated
            timeout_s = compute_dynamic_full_timeout_s(sec_per_step, args.total_steps)
        else:
            rank, max_seq, timeout_s = 64, 8192, CANARY_TIMEOUT_S

        est = estimate_job_cost_usd(
            timeout_s=timeout_s, boot_disk_gb=DEFAULT_BOOT_DISK_GB, region=args.region
        )
        print(
            f"Estimate [{args.mode} | {args.region} | timeout={timeout_s}s | r={rank} | seq={max_seq}]: "
            f"gpu<=${est['gpu_usd']:.2f} + disk<=${est['disk_usd']:.2f} = ${est['total_usd']:.2f} (cap=${cap:.2f})"
        )
        if not (math.isfinite(cap) and cap > 0):
            print(
                f"Refusing submit: --max-usd-cap must be a finite positive number, got {cap!r}.",
                file=sys.stderr,
            )
            return 2
        if est["total_usd"] > cap:
            print(
                f"Refusing submit: worst-case cost ${est['total_usd']:.2f} exceeds --max-usd-cap ${cap:.2f}.",
                file=sys.stderr,
            )
            return 2
        if not args.yes:
            try:
                ans = (
                    input("Proceed to submit Vertex AI Spot job? [y/N]: ")
                    .strip()
                    .lower()
                )
            except EOFError:
                print(
                    "Aborted: no interactive confirmation available.", file=sys.stderr
                )
                return 2
            if ans != "y":
                print("Aborted by user.")
                return 2
        data_uri = f"{bucket.rstrip('/')}/phase3_sft/{args.run_id}/data"
        rc_up, _o, e = cmd_runner(
            [
                "gcloud",
                "storage",
                "cp",
                str(args.dataset_dir / "train.jsonl"),
                str(args.dataset_dir / "val.jsonl"),
                data_uri + "/",
            ]
        )
        if rc_up != 0:
            print(f"Dataset upload failed: {e}", file=sys.stderr)
            return 1
        spec = build_vertex_custom_job_spec(
            display_name=f"phase3-{args.mode}-{args.run_id}",
            image_uri=image_uri,
            bucket_uri=bucket,
            run_id=args.run_id,
            mode=args.mode,
            timeout_s=timeout_s,
            rank=rank,
            max_seq_length=max_seq,
        )
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        ) as fh:
            json.dump(spec, fh, indent=2)
            cfg_path = Path(fh.name)
        try:
            rc, out, e = cmd_runner(
                [
                    "gcloud",
                    "ai",
                    "custom-jobs",
                    "create",
                    f"--project={project}",
                    f"--region={args.region}",
                    f"--display-name=phase3-{args.mode}-{args.run_id}",
                    f"--config={cfg_path}",
                ]
            )
        finally:
            cfg_path.unlink(missing_ok=True)
        if rc != 0:
            print(f"Vertex job submit failed: {e}", file=sys.stderr)
            return 1
        print(out)
        return 0
    if args.pull_and_convert:
        bucket = _require_bucket(args.bucket)
        if bucket is None:
            return 2
        out_dir = args.out_dir or (
            Path(os.environ["USERPROFILE"]) / ".local" / "llama-server" / "models"
        )
        base_gguf = args.base_gguf or (
            Path(os.environ["USERPROFILE"])
            / ".local"
            / "llama-server"
            / "models"
            / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf"
        )
        local_art = DEFAULT_DATASET_DIR / "artifacts" / args.run_id
        local_art.mkdir(parents=True, exist_ok=True)
        converted = 0
        if args.mode == "canary":
            gcs_canary = f"{bucket.rstrip('/')}/phase3_sft/{args.run_id}/outputs/canary"
            report_path = args.canary_report
            if report_path is None:
                fetched_report = local_art / "canary_report.json"
                rc_cr, _o_cr, e_cr = cmd_runner(
                    [
                        "gcloud",
                        "storage",
                        "cp",
                        f"{gcs_canary}/canary_report.json",
                        str(fetched_report),
                    ]
                )
                if rc_cr != 0:
                    print(
                        f"Error: could not fetch canary_report.json: {e_cr}",
                        file=sys.stderr,
                    )
                    return 1
                report_path = fetched_report
            rank_seq = _read_canary_rank_seq(report_path)
            if rank_seq is None:
                return 2
            rank, max_seq = rank_seq
            targets = [
                (
                    f"{gcs_canary}/probe_r{rank}_{max_seq}/best_adapter",
                    "best_adapter",
                    "canary",
                )
            ]
        else:
            gcs_full = f"{bucket.rstrip('/')}/phase3_sft/{args.run_id}/outputs/full"
            targets = [
                (f"{gcs_full}/epoch1_adapter", "epoch1_adapter", "epoch1"),
                (f"{gcs_full}/best_adapter", "best_adapter", "best"),
            ]
        for gcs_adapter_uri, sub, tag in targets:
            rc, _o, e = cmd_runner(
                ["gcloud", "storage", "cp", "-r", gcs_adapter_uri, str(local_art)]
            )
            if rc != 0:
                print(f"Warning: could not fetch {sub}: {e}", file=sys.stderr)
                continue
            cfg_path = local_art / sub / "adapter_config.json"
            st_path = local_art / sub / "adapter_model.safetensors"
            if not cfg_path.is_file() or not st_path.is_file():
                print(
                    f"Warning: missing adapter files for {sub} in {local_art / sub}",
                    file=sys.stderr,
                )
                continue
            gguf_out = (
                out_dir / f"gemma-4-26B-A4B-tien-hiep-sft-{args.run_id}-{tag}.lora.gguf"
            )
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            alpha = float(cfg.get("lora_alpha", cfg.get("r", 64)))
            convert_peft_to_gguf_lora(
                base_gguf_path=base_gguf,
                safetensors_path=st_path,
                out_path=gguf_out,
                alpha=alpha,
            )
            converted += 1
            print(f"Converted {sub} -> {gguf_out}")
        if converted == 0:
            print(
                f"Error: no adapters were pulled and converted for run {args.run_id}.",
                file=sys.stderr,
            )
            return 1
        return 0
    if args.cleanup_cloud:
        bucket = _require_bucket(args.bucket)
        if bucket is None:
            return 2
        rc1, _o1, e1 = cmd_runner(
            [
                "gcloud",
                "artifacts",
                "docker",
                "images",
                "delete",
                image_uri,
                "--delete-tags",
                "--quiet",
            ]
        )
        rc2, _o2, e2 = cmd_runner(
            [
                "gcloud",
                "storage",
                "rm",
                "-r",
                f"{bucket.rstrip('/')}/phase3_sft/{args.run_id}",
            ]
        )
        rc3, e3 = 0, ""
        if args.include_staged_model:
            rc3, _o3, e3 = cmd_runner(
                [
                    "gcloud",
                    "storage",
                    "rm",
                    "-r",
                    f"{bucket.rstrip('/')}/{DEFAULT_MODEL_GCS_SUBPATH}",
                ]
            )
        if rc1 != 0 or rc2 != 0 or rc3 != 0:
            print(
                f"Cleanup warnings: ar={e1!r} gcs={e2!r} model={e3!r}",
                file=sys.stderr,
            )
            return 1
        print("Cloud image and run artifacts deleted cleanly.")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
