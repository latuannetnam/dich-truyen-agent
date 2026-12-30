"""Verified difficulty calibration artifact loader for auto routing."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from dich_truyen_agent.orchestrator.difficulty import verify_anchors

DEFAULT_MODEL_FINGERPRINT: dict[str, Any] = {
    "model": "gemma-4-26b-a4b-qat",
    "quant": "qat",
    "lora": None,
    "tokenizer": "jieba-0.42.1",
}


def canonical_calibration_digest(artifact: dict[str, Any]) -> str:
    body = {k: v for k, v in artifact.items() if k != "digest"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def load_calibration(
    path: Path,
    expected_digest: str,
    *,
    expected_fingerprint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Load and cryptographically verify a pinned difficulty calibration artifact."""
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        raise ValueError(f"calibration artifact missing or symlink: {p.name}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("calibration artifact must be a JSON object")

    actual_digest = canonical_calibration_digest(data)
    if (
        not expected_digest
        or data.get("digest") != expected_digest
        or actual_digest != expected_digest
    ):
        raise ValueError(
            f"calibration digest mismatch: expected {expected_digest!r}, got {actual_digest!r}"
        )

    anchors = data.get("anchors")
    if not isinstance(anchors, dict):
        raise ValueError("calibration artifact missing anchors")
    verify_anchors(anchors)

    if expected_fingerprint is not None:
        got_fp = data.get("model_fingerprint")
        if got_fp != expected_fingerprint:
            raise ValueError(
                f"calibration model_fingerprint mismatch: expected {expected_fingerprint!r}, got {got_fp!r}"
            )
    return data


def resolve_calibration_path(
    cal_path: str | Path, project_root: Path | None = None
) -> Path:
    """Resolve a calibration artifact path, anchoring relative paths to project_root."""
    p = Path(cal_path)
    if p.is_absolute() or project_root is None:
        return p
    return Path(project_root) / p


def resolve_calibration_from_env(
    *,
    resume: bool,
    saved_policy: dict[str, Any] | None = None,
    env_file: Path | None = None,
) -> tuple[str | None, str | None]:
    """Return (path, digest) from pinned policy on resume, or OS env / .env on new runs."""
    if resume:
        saved = saved_policy or {}
        return (
            saved.get("difficulty_calibration_path"),
            saved.get("difficulty_calibration_digest"),
        )
    from dich_truyen_agent.orchestrator.models import _read_env_value

    env_path = _read_env_value("DICH_TRUYEN_DIFFICULTY_CALIBRATION", env_file)
    env_digest = _read_env_value("DICH_TRUYEN_DIFFICULTY_DIGEST", env_file)
    return (
        env_path.strip() if env_path and env_path.strip() else None,
        env_digest.strip() if env_digest and env_digest.strip() else None,
    )


BUNDLED_DEFAULT_CALIBRATION_RELPATH = "templates/calibration/v2130-gemma4-26b-qat.json"
BUNDLED_DEFAULT_CALIBRATION_DIGEST = (
    "5338dd93321e6e41b87783dd69dcdfb5844d2c9e3ad066a80728c5c2f1f54646"
)


def _format_calibration_remediation(detail: str, workspace_hint: str) -> str:
    return (
        f"[Nguyên nhân] Cấu hình calibration cho `--engine auto` không hợp lệ: {detail}.\n"
        "[Cách khắc phục] Khai báo đủ cặp `DICH_TRUYEN_DIFFICULTY_CALIBRATION` và "
        "`DICH_TRUYEN_DIFFICULTY_DIGEST` đúng trong `.env`, hoặc xóa cả hai biến này "
        f"để dùng bản mặc định `{BUNDLED_DEFAULT_CALIBRATION_RELPATH}`.\n"
        f"[Lệnh chạy tiếp] uv run python main.py orchestrate --workspace {workspace_hint} --resume"
    )


def resolve_auto_calibration(
    config: Any,
    *,
    project_root: Path | None,
    resume: bool,
    saved_policy: dict[str, Any] | None = None,
    env_file: Path | None = None,
) -> dict[str, Any]:
    """Resolve explicit, env, or bundled default calibration with remediation pause."""
    workspace_hint = str(getattr(config, "workspace_root", None) or "<workspace>")
    cfg_path = getattr(config, "difficulty_calibration_path", None)
    cfg_digest = getattr(config, "difficulty_calibration_digest", None)

    if cfg_path or cfg_digest:
        cal_path = str(cfg_path).strip() if cfg_path else None
        cal_digest = str(cfg_digest).strip() if cfg_digest else None
        if not (cal_path and cal_digest):
            return {
                "ok": False,
                "status": "paused",
                "error_code": "calibration_remediation_required",
                "error_message": _format_calibration_remediation(
                    "chỉ khai báo 1 trong 2 giá trị đường dẫn/digest", workspace_hint
                ),
            }
    else:
        cal_path, cal_digest = resolve_calibration_from_env(
            resume=resume, saved_policy=saved_policy, env_file=env_file
        )
        if bool(cal_path) != bool(cal_digest):
            return {
                "ok": False,
                "status": "paused",
                "error_code": "calibration_remediation_required",
                "error_message": _format_calibration_remediation(
                    "chỉ khai báo 1 trong 2 biến DICH_TRUYEN_DIFFICULTY_CALIBRATION / DICH_TRUYEN_DIFFICULTY_DIGEST",
                    workspace_hint,
                ),
            }
        if not cal_path and not cal_digest:
            cal_path = BUNDLED_DEFAULT_CALIBRATION_RELPATH
            cal_digest = BUNDLED_DEFAULT_CALIBRATION_DIGEST

    try:
        resolved_p = resolve_calibration_path(cal_path, project_root=project_root)
        loaded_cal = load_calibration(
            resolved_p,
            cal_digest,
            expected_fingerprint=DEFAULT_MODEL_FINGERPRINT,
        )
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "status": "paused",
            "error_code": "calibration_remediation_required",
            "error_message": _format_calibration_remediation(str(exc), workspace_hint),
        }

    return {
        "ok": True,
        "anchors": loaded_cal.get("anchors"),
        "calibration_path": cal_path,
        "calibration_digest": cal_digest,
    }
