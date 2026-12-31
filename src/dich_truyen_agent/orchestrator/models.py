from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any, Literal
import uuid

from pydantic import BaseModel, Field, field_validator, model_validator

PHASES = ("crawl", "translate", "qa", "export")
VALID_START_AT = ("auto", "crawl", "translate", "qa", "export")
VALID_STOP_AFTER = ("crawl", "translate", "qa", "export")
DEFAULT_FALLBACK_MODEL = "claude-sonnet-5-5-medium"


def _read_env_value(key: str, env_file: Path | None = None) -> str | None:
    """Read an environment setting with OS env taking precedence over a .env file."""
    env_val = os.environ.get(key)
    if env_val is not None and env_val.strip():
        return env_val.strip()

    if env_file and env_file.is_file():
        prefix = f"{key}="
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if stripped.startswith(prefix):
                    val = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                    if val:
                        return val
        except Exception:
            pass
    return None


QUALITY_REVISIONS = {
    "legacy": "legacy-v2112",
    "balanced": "balanced-v1",
    "easy": "easy-v2",
}
SUPPORTED_EASY_REVISIONS: frozenset[str] = frozenset({"easy-v1", "easy-v2"})
DEFAULT_ENGINE = "auto"
DEFAULT_QUALITY_PROFILE = "easy"
DEFAULT_QA_MODE = "selective"
VALID_ENGINES = ("agy", "hybrid", "auto")
VALID_QA_MODES = ("selective", "full")
VALID_QA_REPAIRS = ("report", "auto")
CHUNK_DEFAULTS = {"threshold": 6500, "target": 4000}


def quality_snapshot(policy: dict) -> dict:
    """Normalize missing legacy fields for history, preserving unknown revisions."""
    profile = policy.get("hybrid_quality_profile", "legacy")
    result = {
        "hybrid_quality_profile": profile,
        "hybrid_quality_revision": policy.get(
            "hybrid_quality_revision", QUALITY_REVISIONS.get(profile)
        ),
    }
    for name, default in CHUNK_DEFAULTS.items():
        number = f"hybrid_chunk_{name}_cjk"
        flag = f"hybrid_chunk_{name}_explicit"
        result[number] = policy.get(number, default)
        result[flag] = policy.get(flag, result[number] != default)
    return result


def resolve_quality_policy(saved: dict, overrides: dict) -> dict:
    """Decode pinned settings without consulting new-run defaults or environment."""
    saved = quality_snapshot(saved)
    key = "hybrid_quality_profile"
    profile = overrides.get(key, saved[key])
    if profile not in QUALITY_REVISIONS:
        raise ValueError(
            f"Invalid hybrid quality profile {profile!r}. Choose --hybrid-quality-profile legacy, balanced, or easy"
        )
    saved_rev = saved.get("hybrid_quality_revision")
    revision = QUALITY_REVISIONS[profile]
    if key not in overrides and saved_rev is not None and saved_rev != revision:
        if profile == "easy" and saved_rev in SUPPORTED_EASY_REVISIONS:
            revision = saved_rev
        else:
            raise ValueError(
                f"Unsupported hybrid quality revision {saved_rev!r}. Select --hybrid-quality-profile legacy, balanced, or easy explicitly"
            )
    result = {key: profile, "hybrid_quality_revision": revision}
    for name in CHUNK_DEFAULTS:
        number = f"hybrid_chunk_{name}_cjk"
        flag = f"hybrid_chunk_{name}_explicit"
        result[flag] = number in overrides or saved[flag]
        if number in overrides:
            if overrides[number] <= 0:
                raise ValueError(f"{number} must be positive")
            result[number] = overrides[number]
    return result


def _canonical_policy_digest(payload: dict[str, Any]) -> str:
    canonical = {k: v for k, v in payload.items() if k != "policy_digest"}
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def resolve_easy_policy(
    saved: dict[str, Any],
    overrides: dict[str, Any],
    *,
    resume: bool,
    env_file: Path | None = None,
) -> dict[str, Any]:
    """Resolve v2.12 routing/easy/QA policy with strict provenance and resume pinning.

    When resume=True, environment variables are never consulted so mid-run env changes
    cannot drift a pinned run policy. Legacy saved dicts lacking v2.12 fields are
    decoded cleanly without inventing easy defaults.
    """
    saved = dict(saved or {})
    overrides = dict(overrides or {})

    # Determine requested_engine
    if "engine" in overrides and overrides["engine"] is not None:
        requested_engine = str(overrides["engine"]).strip().lower()
    elif "requested_engine" in overrides and overrides["requested_engine"] is not None:
        requested_engine = str(overrides["requested_engine"]).strip().lower()
    elif resume:
        saved_req = saved.get("requested_engine") or saved.get("engine") or "agy"
        requested_engine = str(saved_req).strip().lower()
    else:
        saved_req = (
            saved.get("requested_engine") or saved.get("engine") or DEFAULT_ENGINE
        )
        requested_engine = str(saved_req).strip().lower()

    if requested_engine not in VALID_ENGINES:
        raise ValueError(
            f"Invalid engine {requested_engine!r}. Choose one of {VALID_ENGINES}"
        )

    # Reject conflicting env profile only on new auto/easy runs
    env_profile_raw: str | None = None
    if not resume:
        env_profile_raw = _read_env_value(
            "DICH_TRUYEN_HYBRID_QUALITY_PROFILE", env_file
        )
        if env_profile_raw is not None:
            env_profile_raw = env_profile_raw.strip().lower()

    explicit_profile_override = overrides.get("hybrid_quality_profile")
    if explicit_profile_override is not None:
        explicit_profile_override = str(explicit_profile_override).strip().lower()
        if explicit_profile_override not in QUALITY_REVISIONS:
            raise ValueError(
                f"Invalid hybrid quality profile {explicit_profile_override!r}. Choose legacy, balanced, or easy"
            )

    # Validate unknown saved revision if profile not explicitly overridden
    saved_profile = saved.get("hybrid_quality_profile", "legacy")
    saved_revision = saved.get(
        "hybrid_quality_revision", QUALITY_REVISIONS.get(saved_profile)
    )
    if (
        explicit_profile_override is None
        and saved_profile in QUALITY_REVISIONS
        and saved_revision != QUALITY_REVISIONS[saved_profile]
        and not (saved_profile == "easy" and saved_revision in SUPPORTED_EASY_REVISIONS)
    ):
        raise ValueError(
            f"Unsupported hybrid quality revision {saved_revision!r}. Select --hybrid-quality-profile legacy, balanced, or easy explicitly"
        )
    if explicit_profile_override is None and saved_profile not in QUALITY_REVISIONS:
        raise ValueError(
            f"Unsupported hybrid quality profile {saved_profile!r}. Select --hybrid-quality-profile legacy, balanced, or easy explicitly"
        )

    # Resolve profile and check auto conflicts
    if requested_engine == "auto":
        if (
            explicit_profile_override is not None
            and explicit_profile_override != "easy"
        ):
            raise ValueError(
                f"Conflicting options: --engine auto requires easy profile, got {explicit_profile_override!r}"
            )
        if not resume and env_profile_raw is not None and env_profile_raw != "easy":
            raise ValueError(
                f"Conflicting environment DICH_TRUYEN_HYBRID_QUALITY_PROFILE={env_profile_raw!r} with --engine auto"
            )
        profile = "easy"
        profile_explicit = bool(
            explicit_profile_override == "easy"
            or saved.get("hybrid_quality_profile_explicit", False)
        )
    else:
        if explicit_profile_override is not None:
            profile = explicit_profile_override
            profile_explicit = True
        elif resume and saved.get("hybrid_quality_profile") is not None:
            profile = str(saved["hybrid_quality_profile"]).strip().lower()
            profile_explicit = bool(saved.get("hybrid_quality_profile_explicit", False))
        elif saved.get("hybrid_quality_profile") is not None:
            profile = str(saved["hybrid_quality_profile"]).strip().lower()
            profile_explicit = bool(saved.get("hybrid_quality_profile_explicit", False))
        elif env_profile_raw is not None:
            if env_profile_raw not in QUALITY_REVISIONS:
                raise ValueError(
                    f"Invalid DICH_TRUYEN_HYBRID_QUALITY_PROFILE={env_profile_raw!r}"
                )
            profile = env_profile_raw
            profile_explicit = True
        else:
            profile = (
                "legacy"
                if (resume or requested_engine == "agy")
                else DEFAULT_QUALITY_PROFILE
            )
            profile_explicit = False

    if (
        profile == "easy"
        and explicit_profile_override is None
        and resume
        and saved.get("hybrid_quality_revision") in SUPPORTED_EASY_REVISIONS
    ):
        revision = str(saved["hybrid_quality_revision"])
    else:
        revision = QUALITY_REVISIONS[profile]
    is_easy_or_auto = requested_engine == "auto" or profile == "easy"

    # Reject explicit legacy hybrid_glossary_mode combined with auto/easy
    glossary_mode_explicit = bool(
        overrides.get("hybrid_glossary_mode_explicit")
        or (
            "hybrid_glossary_mode" in overrides
            and overrides["hybrid_glossary_mode"] is not None
        )
    )
    if is_easy_or_auto and glossary_mode_explicit:
        raise ValueError(
            "Explicit --hybrid-glossary-mode cannot be combined with --engine auto or --hybrid-quality-profile easy"
        )

    # Resolve effective_engine (None when auto has not yet decided)
    if "effective_engine" in overrides:
        eff_raw = overrides["effective_engine"]
        if eff_raw is not None and eff_raw not in ("agy", "hybrid"):
            raise ValueError(
                f"effective_engine must be 'agy', 'hybrid', or None; got {eff_raw!r}"
            )
        effective_engine: str | None = eff_raw
    elif requested_engine == "auto":
        saved_eff = saved.get("effective_engine")
        if saved_eff in ("agy", "hybrid"):
            effective_engine = saved_eff
        else:
            effective_engine = None
    else:
        effective_engine = requested_engine

    # Resolve QA mode (selective default before dev acceptance)
    raw_qa_mode = overrides.get("qa_mode")
    if raw_qa_mode is None:
        raw_qa_mode = overrides.get("hybrid_qa_mode")
    if raw_qa_mode is not None:
        qa_mode = str(raw_qa_mode).strip().lower()
        if qa_mode not in VALID_QA_MODES:
            raise ValueError(
                f"Invalid qa_mode {qa_mode!r}. Choose one of {VALID_QA_MODES}"
            )
        if not is_easy_or_auto:
            raise ValueError(
                "--hybrid-qa-mode is only supported with --engine auto or --hybrid-quality-profile easy"
            )
        qa_mode_explicit = True
    elif saved.get("qa_mode") is not None:
        qa_mode = str(saved["qa_mode"]).strip().lower()
        if qa_mode not in VALID_QA_MODES:
            raise ValueError(f"Invalid saved qa_mode {qa_mode!r}")
        qa_mode_explicit = bool(saved.get("qa_mode_explicit", False))
    elif is_easy_or_auto:
        qa_mode = DEFAULT_QA_MODE
        qa_mode_explicit = False
    else:
        qa_mode = None
        qa_mode_explicit = False

    # Resolve QA repair policy
    qa_only = bool(
        overrides.get("qa_only")
        or (overrides.get("start_at") == "qa" and overrides.get("stop_after") == "qa")
        or (
            resume and saved.get("start_at") == "qa" and saved.get("stop_after") == "qa"
        )
    )
    raw_qa_repair = overrides.get("qa_repair")
    if raw_qa_repair is not None:
        qa_repair = str(raw_qa_repair).strip().lower()
        if qa_repair not in VALID_QA_REPAIRS:
            raise ValueError(
                f"Invalid qa_repair {qa_repair!r}. Choose one of {VALID_QA_REPAIRS}"
            )
        if qa_repair == "auto" and not (is_easy_or_auto or qa_only):
            raise ValueError(
                "--qa-repair auto is only supported with --engine auto, --hybrid-quality-profile easy, or QA-only easy repair"
            )
        qa_repair_explicit = True
    elif saved.get("qa_repair") is not None:
        qa_repair = str(saved["qa_repair"]).strip().lower()
        if qa_repair not in VALID_QA_REPAIRS:
            raise ValueError(f"Invalid saved qa_repair {qa_repair!r}")
        qa_repair_explicit = bool(saved.get("qa_repair_explicit", False))
    elif qa_only:
        qa_repair = "report"
        qa_repair_explicit = False
    elif is_easy_or_auto:
        qa_repair = "auto"
        qa_repair_explicit = False
    else:
        qa_repair = "report"
        qa_repair_explicit = False

    # Preserve chunk & model provenance
    saved_snap = quality_snapshot(saved)
    chunk_overrides = {
        k: v
        for k, v in overrides.items()
        if k in ("hybrid_chunk_threshold_cjk", "hybrid_chunk_target_cjk")
        and v is not None
    }
    chunk_resolved = resolve_quality_policy(
        {
            **saved_snap,
            "hybrid_quality_profile": profile,
            "hybrid_quality_revision": revision,
        },
        {"hybrid_quality_profile": profile, **chunk_overrides},
    )

    result: dict[str, Any] = {
        "requested_engine": requested_engine,
        "effective_engine": effective_engine,
        "hybrid_quality_profile": profile,
        "hybrid_quality_revision": revision,
        "hybrid_quality_profile_explicit": profile_explicit,
        "qa_mode": qa_mode,
        "qa_mode_explicit": qa_mode_explicit,
        "qa_repair": qa_repair,
        "qa_repair_explicit": qa_repair_explicit,
        "hybrid_chunk_threshold_cjk": chunk_resolved.get(
            "hybrid_chunk_threshold_cjk", saved_snap["hybrid_chunk_threshold_cjk"]
        ),
        "hybrid_chunk_threshold_explicit": chunk_resolved[
            "hybrid_chunk_threshold_explicit"
        ],
        "hybrid_chunk_target_cjk": chunk_resolved.get(
            "hybrid_chunk_target_cjk", saved_snap["hybrid_chunk_target_cjk"]
        ),
        "hybrid_chunk_target_explicit": chunk_resolved["hybrid_chunk_target_explicit"],
        "llama_mtp_model": overrides.get(
            "llama_mtp_model", saved.get("llama_mtp_model")
        ),
        "llama_mtp_disabled": bool(
            overrides.get("llama_mtp_disabled", saved.get("llama_mtp_disabled", False))
        ),
        "llama_mtp_model_explicit": bool(
            overrides.get(
                "llama_mtp_model_explicit", saved.get("llama_mtp_model_explicit", False)
            )
        ),
        "llama_lora": overrides.get("llama_lora", saved.get("llama_lora")),
        "llama_lora_disabled": bool(
            overrides.get(
                "llama_lora_disabled", saved.get("llama_lora_disabled", False)
            )
        ),
    }
    if overrides.get("difficulty_calibration_path") is not None:
        result["difficulty_calibration_path"] = overrides["difficulty_calibration_path"]
    elif saved.get("difficulty_calibration_path") is not None:
        result["difficulty_calibration_path"] = saved["difficulty_calibration_path"]
    if overrides.get("difficulty_calibration_digest") is not None:
        result["difficulty_calibration_digest"] = overrides[
            "difficulty_calibration_digest"
        ]
    elif saved.get("difficulty_calibration_digest") is not None:
        result["difficulty_calibration_digest"] = saved["difficulty_calibration_digest"]

    result["policy_digest"] = _canonical_policy_digest(result)
    return result


class OrchestratorConfig(BaseModel):
    """Configuration for an orchestrator run, validating CLI arguments, env vars, and defaults."""

    run_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    workspace_root: Path
    start_at: str = "auto"
    stop_after: str = "export"
    scope_limit: int | None = Field(default=None, gt=0)
    source_url: str | None = None
    book_slug: str | None = None
    title: str | None = None
    author: str | None = None
    style: str | None = None
    formats: list[str] = Field(default_factory=lambda: ["epub", "txt"])
    batch_size: int | None = None
    timeout_seconds: int = 1800
    crawl_timeout_seconds: int = 1800
    translation_timeout_seconds: int = 1800
    qa_timeout_seconds: int = 600
    export_timeout_seconds: int = 600
    max_repair_attempts: int = 3
    max_chapter_attempts: int = 3
    auto_approve: bool = False
    allow_warnings: bool = False
    allow_harness_permission_bypass: bool = False
    global_model: str | None = None
    translation_model: str | None = None
    escalation_model: str | None = None
    fallback_model: str | None = None
    fallback_model_explicit: bool = False
    seed_chapters: int = Field(default=3, ge=0)
    quota_floor_5h: float = Field(default=0.10, ge=0.0, lt=1.0)
    quota_floor_weekly: float = Field(default=0.10, ge=0.0, lt=1.0)
    quota_auto_wait_5h: bool = True
    effective_model: str = "unknown"
    engine: Literal["agy", "hybrid", "auto"] = DEFAULT_ENGINE
    requested_engine: Literal["agy", "hybrid", "auto"] | None = None
    effective_engine: Literal["agy", "hybrid"] | None = None
    llama_url: str = "http://127.0.0.1:1235"
    llama_bin: str | None = None
    llama_model: str | None = None
    llama_mtp_model: str | None = None
    llama_mtp_disabled: bool = False
    llama_mtp_model_explicit: bool = False
    llama_lora: str | None = None
    llama_lora_disabled: bool = False
    llama_n_cpu_moe: int | None = Field(default=None, ge=0)
    llama_autostart: bool = True
    hybrid_quality_profile: Literal["legacy", "balanced", "easy"] = (
        DEFAULT_QUALITY_PROFILE
    )
    hybrid_quality_revision: str = QUALITY_REVISIONS[DEFAULT_QUALITY_PROFILE]
    hybrid_quality_profile_explicit: bool = Field(default=False, exclude=True)
    hybrid_chunk_threshold_explicit: bool = False
    hybrid_chunk_target_explicit: bool = False
    hybrid_chunk_threshold_cjk: int = Field(default=6500, gt=0)
    hybrid_chunk_target_cjk: int = Field(default=4000, gt=0)
    hybrid_max_local_cjk: int = Field(default=0, ge=0)
    hybrid_glossary_mode: Literal["agy", "local", "off"] = "agy"
    hybrid_glossary_window_chapters: int = Field(default=10, gt=0)
    hybrid_glossary_batch_candidates: int = Field(default=150, gt=0)
    qa_mode: Literal["selective", "full"] | None = None
    qa_mode_explicit: bool = False
    qa_repair: Literal["report", "auto"] | None = None
    qa_repair_explicit: bool = False
    qa_repair_manifest: str | None = None
    difficulty_calibration_path: str | None = None
    difficulty_calibration_digest: str | None = None
    policy_digest: str | None = None

    @model_validator(mode="before")
    @classmethod
    def capture_quality_inputs(cls, values):
        if not isinstance(values, dict):
            return values
        values = dict(values)
        values.setdefault(
            "hybrid_quality_profile_explicit", "hybrid_quality_profile" in values
        )
        eng = str(values.get("engine", DEFAULT_ENGINE) or DEFAULT_ENGINE).lower()
        default_prof = "legacy" if eng == "agy" else DEFAULT_QUALITY_PROFILE
        values.setdefault("hybrid_quality_profile", default_prof)
        for name in CHUNK_DEFAULTS:
            values.setdefault(
                f"hybrid_chunk_{name}_explicit", f"hybrid_chunk_{name}_cjk" in values
            )
        return {**values, **resolve_quality_policy(values, {})}

    @field_validator("run_id")
    @classmethod
    def validate_run_id_uuid(cls, v: str) -> str:
        try:
            uuid.UUID(v)
        except ValueError as err:
            raise ValueError(f"run_id must be a valid UUID string: {err}") from err
        return v

    @field_validator("start_at")
    @classmethod
    def validate_start_at(cls, v: str) -> str:
        if v not in VALID_START_AT:
            raise ValueError(
                f"invalid start_at: {v!r}; must be one of {VALID_START_AT}"
            )
        return v

    @field_validator("stop_after")
    @classmethod
    def validate_stop_after(cls, v: str) -> str:
        if v not in VALID_STOP_AFTER:
            raise ValueError(
                f"invalid stop_after: {v!r}; must be one of {VALID_STOP_AFTER}"
            )
        return v

    @field_validator("batch_size")
    @classmethod
    def validate_optional_batch_size(cls, v: int | None) -> int | None:
        if v is not None and v <= 0:
            raise ValueError(f"must be positive: {v}")
        return v

    @field_validator(
        "timeout_seconds",
        "crawl_timeout_seconds",
        "translation_timeout_seconds",
        "qa_timeout_seconds",
        "export_timeout_seconds",
        "max_repair_attempts",
        "max_chapter_attempts",
    )
    @classmethod
    def validate_positive_int(cls, v: int) -> int:
        if v <= 0:
            raise ValueError(f"must be positive: {v}")
        return v

    @model_validator(mode="after")
    def validate_phase_span(self) -> OrchestratorConfig:
        if self.start_at != "auto":
            start_idx = PHASES.index(self.start_at)
            stop_idx = PHASES.index(self.stop_after)
            if start_idx > stop_idx:
                raise ValueError(
                    f"invalid phase span: stop_after ({self.stop_after!r}) cannot precede start_at ({self.start_at!r})"
                )
        return self

    @classmethod
    def resolve_batch_size(
        cls, explicit_batch_size: int | None = None, env_file: Path | None = None
    ) -> int | None:
        """Resolve optional fixed translation batch size; returns None for Adaptive mode."""
        if explicit_batch_size is not None:
            if explicit_batch_size <= 0:
                raise ValueError(f"batch_size must be positive: {explicit_batch_size}")
            return explicit_batch_size

        env_val = _read_env_value("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", env_file)
        if env_val:
            try:
                val = int(env_val.strip())
                if val > 0:
                    return val
            except ValueError:
                pass

        return None

    @classmethod
    def resolve_models(
        cls,
        explicit_global: str | None = None,
        explicit_translation: str | None = None,
        env_file: Path | None = None,
    ) -> tuple[str, str]:
        """Resolve (global_model, translation_model) with cascade precedence:
        CLI explicit -> OS environment variable -> .env file -> fallback defaults.
        """
        resolved_global = (
            explicit_global.strip()
            if explicit_global is not None and explicit_global.strip()
            else _read_env_value("DICH_TRUYEN_GLOBAL_MODEL", env_file)
            or "gemini-4-neon-high"
        )
        resolved_translation = (
            explicit_translation.strip()
            if explicit_translation is not None and explicit_translation.strip()
            else _read_env_value("DICH_TRUYEN_TRANSLATION_MODEL", env_file)
            or "gemini-helium-medium"
        )
        return resolved_global, resolved_translation

    @classmethod
    def resolve_escalation_model(
        cls,
        explicit_escalation: str | None = None,
        env_file: Path | None = None,
    ) -> str:
        """Resolve escalation/seed model with CLI -> env -> .env -> default precedence."""
        if explicit_escalation is not None and explicit_escalation.strip():
            return explicit_escalation.strip()
        val = _read_env_value("DICH_TRUYEN_SEED_MODEL", env_file)
        return val if val else "gemini-4-neon-medium"

    @classmethod
    def resolve_fallback_model(
        cls,
        explicit_fallback: str | None = None,
        env_file: Path | None = None,
    ) -> tuple[str | None, bool]:
        """Resolve cross-family fallback model and whether it was explicitly configured."""
        raw = (
            explicit_fallback.strip()
            if explicit_fallback is not None and explicit_fallback.strip()
            else _read_env_value("DICH_TRUYEN_FALLBACK_MODEL", env_file)
        )
        if raw is not None:
            if raw.lower() in {"none", "off", "false", "0"}:
                return None, False
            return raw, True
        return DEFAULT_FALLBACK_MODEL, False

    @classmethod
    def resolve_seed_chapters(
        cls,
        explicit_seed_chapters: int | None = None,
        env_file: Path | None = None,
    ) -> int:
        """Resolve number of leading chapters routed to the escalation model."""
        if explicit_seed_chapters is not None:
            if explicit_seed_chapters < 0:
                raise ValueError(
                    f"seed_chapters must be >= 0: {explicit_seed_chapters}"
                )
            return explicit_seed_chapters
        val = _read_env_value("DICH_TRUYEN_SEED_CHAPTERS", env_file)
        if val is not None:
            parsed = int(val)
            if parsed < 0:
                raise ValueError(f"DICH_TRUYEN_SEED_CHAPTERS must be >= 0: {parsed}")
            return parsed
        return 3

    @classmethod
    def resolve_quota_settings(
        cls,
        *,
        explicit_floor_5h: float | None = None,
        explicit_floor_weekly: float | None = None,
        explicit_auto_wait_5h: bool | None = None,
        env_file: Path | None = None,
    ) -> tuple[float, float, bool]:
        """Resolve (quota_floor_5h, quota_floor_weekly, quota_auto_wait_5h)."""

        def _parse_float(key: str, default: float) -> float:
            raw = _read_env_value(key, env_file)
            return float(raw) if raw is not None else default

        f5h = (
            explicit_floor_5h
            if explicit_floor_5h is not None
            else _parse_float("DICH_TRUYEN_QUOTA_FLOOR_5H", 0.10)
        )
        fwk = (
            explicit_floor_weekly
            if explicit_floor_weekly is not None
            else _parse_float("DICH_TRUYEN_QUOTA_FLOOR_WEEKLY", 0.10)
        )
        if explicit_auto_wait_5h is not None:
            wait = explicit_auto_wait_5h
        else:
            raw_w = _read_env_value("DICH_TRUYEN_QUOTA_AUTO_WAIT_5H", env_file)
            wait = (
                raw_w.strip().lower() not in {"0", "false", "no", "off"}
                if raw_w is not None
                else True
            )
        return f5h, fwk, wait

    @classmethod
    def resolve_hybrid_settings(
        cls,
        *,
        explicit_engine: str | None = None,
        explicit_quality_profile: str | None = None,
        llama_only: bool = False,
        explicit_llama_url: str | None = None,
        explicit_llama_bin: str | None = None,
        explicit_llama_model: str | None = None,
        explicit_llama_mtp_model: str | None = None,
        explicit_llama_lora: str | None = None,
        explicit_llama_n_cpu_moe: int | None = None,
        explicit_llama_autostart: bool | None = None,
        explicit_chunk_threshold: int | None = None,
        explicit_chunk_target: int | None = None,
        explicit_max_local_cjk: int | None = None,
        explicit_glossary_mode: str | None = None,
        explicit_glossary_window_chapters: int | None = None,
        explicit_glossary_batch_candidates: int | None = None,
        env_file: Path | None = None,
    ) -> dict[str, Any]:
        """Resolve hybrid engine and llama-server settings (CLI -> env -> .env -> default)."""

        def _parse_bool(key: str, default: bool) -> bool:
            raw = _read_env_value(key, env_file)
            if raw is None:
                return default
            return raw.strip().lower() not in {"0", "false", "no", "off"}

        def _parse_int(key: str, default: int) -> int:
            raw = _read_env_value(key, env_file)
            return int(raw) if raw is not None else default

        def _pick_str(
            explicit: str | None, key: str, default: str | None = None
        ) -> str | None:
            if explicit is not None and explicit.strip():
                return explicit.strip()
            env_val = _read_env_value(key, env_file)
            return env_val if env_val is not None else default

        def _pick_optional_path_and_disabled(
            explicit: str | None, key: str
        ) -> tuple[str | None, bool]:
            raw = (
                explicit.strip()
                if explicit is not None and explicit.strip()
                else _read_env_value(key, env_file)
            )
            if raw is None:
                return None, False
            if raw.lower() in {"none", "off", "false", "0"}:
                return None, True
            return raw, False

        def _pick_mtp_setting(
            explicit: str | None, key: str
        ) -> tuple[str | None, bool, bool]:
            is_explicit = explicit is not None and bool(explicit.strip())
            raw = explicit.strip() if is_explicit else _read_env_value(key, env_file)
            if raw is None:
                return None, False, False
            low = raw.strip().lower()
            if low in {"none", "off", "false", "0"}:
                return None, True, is_explicit
            if low in {"builtin", "auto"}:
                return None, False, is_explicit
            return raw.strip(), False, is_explicit

        mtp_model, mtp_disabled, mtp_explicit = _pick_mtp_setting(
            explicit_llama_mtp_model, "DICH_TRUYEN_LLAMA_MTP_MODEL"
        )
        lora_path, lora_disabled = _pick_optional_path_and_disabled(
            explicit_llama_lora, "DICH_TRUYEN_LLAMA_LORA"
        )

        settings = {
            "engine": (
                explicit_engine.strip().lower()
                if explicit_engine is not None and explicit_engine.strip()
                else (
                    _read_env_value("DICH_TRUYEN_ENGINE", env_file) or DEFAULT_ENGINE
                ).lower()
            ),
            "llama_url": _pick_str(
                explicit_llama_url,
                "DICH_TRUYEN_LLAMA_URL",
                "http://127.0.0.1:1235",
            ),
            "llama_bin": _pick_str(explicit_llama_bin, "DICH_TRUYEN_LLAMA_BIN"),
            "llama_model": _pick_str(explicit_llama_model, "DICH_TRUYEN_LLAMA_MODEL"),
            "llama_mtp_model": mtp_model,
            "llama_mtp_disabled": mtp_disabled,
            "llama_mtp_model_explicit": mtp_explicit,
            "llama_lora": lora_path,
            "llama_lora_disabled": lora_disabled,
            "llama_n_cpu_moe": (
                explicit_llama_n_cpu_moe
                if explicit_llama_n_cpu_moe is not None
                else (
                    int(raw_ncmoe)
                    if (
                        raw_ncmoe := _read_env_value(
                            "DICH_TRUYEN_LLAMA_N_CPU_MOE", env_file
                        )
                    )
                    is not None
                    else None
                )
            ),
            "llama_autostart": (
                explicit_llama_autostart
                if explicit_llama_autostart is not None
                else _parse_bool("DICH_TRUYEN_LLAMA_AUTOSTART", True)
            ),
        }
        if llama_only:
            return settings
        profile = _pick_str(
            explicit_quality_profile, "DICH_TRUYEN_HYBRID_QUALITY_PROFILE"
        )
        default_prof = (
            "legacy" if settings["engine"] == "agy" else DEFAULT_QUALITY_PROFILE
        )
        inputs: dict[str, Any] = {
            "hybrid_quality_profile": (profile or default_prof).lower()
        }
        for name, value in (
            ("threshold", explicit_chunk_threshold),
            ("target", explicit_chunk_target),
        ):
            if value is None:
                raw = _read_env_value(
                    f"DICH_TRUYEN_HYBRID_CHUNK_{name.upper()}", env_file
                )
                value = int(raw) if raw is not None else None
            if value is not None:
                inputs[f"hybrid_chunk_{name}_cjk"] = value
        return {
            **settings,
            **{f"hybrid_chunk_{k}_cjk": v for k, v in CHUNK_DEFAULTS.items()},
            **resolve_quality_policy({}, inputs),
            "hybrid_quality_profile_explicit": profile is not None,
            "hybrid_max_local_cjk": (
                explicit_max_local_cjk
                if explicit_max_local_cjk is not None
                else _parse_int("DICH_TRUYEN_HYBRID_MAX_LOCAL_CJK", 0)
            ),
            "hybrid_glossary_mode": (
                explicit_glossary_mode.strip().lower()
                if explicit_glossary_mode is not None and explicit_glossary_mode.strip()
                else (
                    _read_env_value("DICH_TRUYEN_HYBRID_GLOSSARY_MODE", env_file)
                    or "agy"
                ).lower()
            ),
            "hybrid_glossary_window_chapters": (
                explicit_glossary_window_chapters
                if explicit_glossary_window_chapters is not None
                else _parse_int("DICH_TRUYEN_HYBRID_GLOSSARY_WINDOW_CHAPTERS", 10)
            ),
            "hybrid_glossary_batch_candidates": (
                explicit_glossary_batch_candidates
                if explicit_glossary_batch_candidates is not None
                else _parse_int("DICH_TRUYEN_HYBRID_GLOSSARY_BATCH_CANDIDATES", 150)
            ),
        }


class RunPolicy(BaseModel):
    """Execution policy pinned for a run and preserved across pause/resume."""

    scope_limit: int | None = None
    formats: list[str] = Field(default_factory=lambda: ["epub", "txt"])
    auto_approve: bool = False
    allow_warnings: bool = False
    batch_size: int | None = None
    timeout_seconds: int = 1800
    crawl_timeout_seconds: int = 1800
    translation_timeout_seconds: int = 1800
    qa_timeout_seconds: int = 600
    export_timeout_seconds: int = 600
    max_repair_attempts: int = 3
    max_chapter_attempts: int = 3
    global_model: str | None = None
    translation_model: str | None = None
    escalation_model: str | None = None
    fallback_model: str | None = None
    seed_chapters: int = 3
    quota_floor_5h: float = 0.10
    quota_floor_weekly: float = 0.10
    quota_auto_wait_5h: bool = True
    allow_harness_permission_bypass: bool = False
    engine: Literal["agy", "hybrid", "auto"] = "agy"
    requested_engine: Literal["agy", "hybrid", "auto"] | None = None
    effective_engine: Literal["agy", "hybrid"] | None = None
    llama_url: str = "http://127.0.0.1:1235"
    llama_bin: str | None = None
    llama_model: str | None = None
    llama_mtp_model: str | None = None
    llama_mtp_disabled: bool = False
    llama_mtp_model_explicit: bool = False
    llama_lora: str | None = None
    llama_lora_disabled: bool = False
    llama_n_cpu_moe: int | None = None
    llama_autostart: bool = True
    hybrid_quality_profile: Literal["legacy", "balanced", "easy"] = "legacy"
    hybrid_quality_revision: str = "legacy-v2112"
    hybrid_chunk_threshold_explicit: bool = False
    hybrid_chunk_target_explicit: bool = False
    hybrid_chunk_threshold_cjk: int = Field(default=6500, gt=0)
    hybrid_chunk_target_cjk: int = Field(default=4000, gt=0)
    hybrid_max_local_cjk: int = 0
    hybrid_glossary_mode: Literal["agy", "local", "off"] = "agy"
    hybrid_glossary_window_chapters: int = 10
    hybrid_glossary_batch_candidates: int = 150
    qa_mode: Literal["selective", "full"] | None = None
    qa_mode_explicit: bool = False
    qa_repair: Literal["report", "auto"] | None = None
    qa_repair_explicit: bool = False
    difficulty_calibration_path: str | None = None
    difficulty_calibration_digest: str | None = None
    policy_digest: str | None = None

    @model_validator(mode="before")
    @classmethod
    def decode_quality_policy(cls, values):
        if not isinstance(values, dict):
            return values
        return {**values, **resolve_quality_policy(values, {})}

    @classmethod
    def from_config(cls, config: OrchestratorConfig) -> RunPolicy:
        return cls(
            scope_limit=config.scope_limit,
            formats=list(config.formats),
            auto_approve=config.auto_approve,
            allow_warnings=config.allow_warnings,
            batch_size=config.batch_size,
            timeout_seconds=config.timeout_seconds,
            crawl_timeout_seconds=config.crawl_timeout_seconds,
            translation_timeout_seconds=config.translation_timeout_seconds,
            qa_timeout_seconds=config.qa_timeout_seconds,
            export_timeout_seconds=config.export_timeout_seconds,
            max_repair_attempts=config.max_repair_attempts,
            max_chapter_attempts=config.max_chapter_attempts,
            global_model=config.global_model,
            translation_model=config.translation_model,
            escalation_model=config.escalation_model,
            fallback_model=config.fallback_model,
            seed_chapters=config.seed_chapters,
            quota_floor_5h=config.quota_floor_5h,
            quota_floor_weekly=config.quota_floor_weekly,
            quota_auto_wait_5h=config.quota_auto_wait_5h,
            allow_harness_permission_bypass=config.allow_harness_permission_bypass,
            engine=config.engine,
            requested_engine=config.requested_engine,
            effective_engine=config.effective_engine,
            llama_url=config.llama_url,
            llama_bin=config.llama_bin,
            llama_model=config.llama_model,
            llama_mtp_model=config.llama_mtp_model,
            llama_mtp_disabled=config.llama_mtp_disabled,
            llama_mtp_model_explicit=config.llama_mtp_model_explicit,
            llama_lora=config.llama_lora,
            llama_lora_disabled=config.llama_lora_disabled,
            llama_n_cpu_moe=config.llama_n_cpu_moe,
            llama_autostart=config.llama_autostart,
            hybrid_quality_profile=config.hybrid_quality_profile,
            hybrid_quality_revision=config.hybrid_quality_revision,
            hybrid_chunk_threshold_explicit=config.hybrid_chunk_threshold_explicit,
            hybrid_chunk_target_explicit=config.hybrid_chunk_target_explicit,
            hybrid_chunk_threshold_cjk=config.hybrid_chunk_threshold_cjk,
            hybrid_chunk_target_cjk=config.hybrid_chunk_target_cjk,
            hybrid_max_local_cjk=config.hybrid_max_local_cjk,
            hybrid_glossary_mode=config.hybrid_glossary_mode,
            hybrid_glossary_window_chapters=config.hybrid_glossary_window_chapters,
            hybrid_glossary_batch_candidates=config.hybrid_glossary_batch_candidates,
            qa_mode=config.qa_mode,
            qa_mode_explicit=config.qa_mode_explicit,
            qa_repair=config.qa_repair,
            qa_repair_explicit=config.qa_repair_explicit,
            difficulty_calibration_path=config.difficulty_calibration_path,
            difficulty_calibration_digest=config.difficulty_calibration_digest,
            policy_digest=config.policy_digest,
        )


class RunSummary(BaseModel):
    """Compact summary persisted to reports/runs/<run_id>/run_summary.json."""

    schema_version: int = 1
    run_id: str
    status: str = "running"  # running, paused, blocked, completed, error, superseded
    start_at: str
    stop_after: str
    selected_span: tuple[str, str]
    current_phase: str
    requested_formats: list[str]
    global_model: str | None = None
    translation_model: str | None = None
    effective_model: str = "unknown"
    allow_harness_permission_bypass: bool = False
    run_policy: dict[str, Any] | None = None
    source_scope_digest: str | None = None
    scope_summary: str | None = None
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    completed_chapters: int = 0
    total_chapters: int = 0
    pending_approval: str | None = None
    approval_report_path: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    invocations: list[dict[str, Any]] = Field(default_factory=list)
    report_paths: list[str] = Field(default_factory=list)
    total_usage: dict[str, int] = Field(default_factory=dict)
    cache_hit_ratio: float = 0.0
    quota_snapshots: list[dict[str, Any]] = Field(default_factory=list)
    quota_wait_events: list[dict[str, Any]] = Field(default_factory=list)
    retry_summary: dict[str, Any] = Field(default_factory=dict)
    hybrid_summary: dict[str, Any] = Field(default_factory=dict)


class RunOutcome(BaseModel):
    """Public outcome returned after an orchestrator run execution."""

    status: str  # "completed", "paused", "blocked", "error"
    run_id: str
    selected_span: tuple[str, str]
    current_phase: str
    pending_approval: str | None = None
    approval_report_path: str | None = None
    approval_report_hash: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    exit_code: int = 0
    next_command: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
