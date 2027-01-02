from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import uuid4

from dich_truyen_agent.hybrid_warnings import QualityRecord
from .easy_prompt import (
    EASY_SAMPLING,
    describe_author_note_fidelity_issues,
    find_bracket_fidelity_bad_lines,
    has_severe_bracket_collapse,
    is_runtime_author_note,
    plan_easy,
    render_easy_span,
)
from .easy_terms import sanitize_archaic_pronoun_fields
from .hybrid_budget import is_cut
from .hybrid_prompt import accepted_tail, select_glossary, plan_prompt
from .hybrid_chunks import (
    ChunkPlan,
    rebuild_source,
    split_for_budget,
    split_for_retry,
    plan_ranges,
    plan_chapter,
)
from .hybrid_policy import QualityDecision, assess
from .hybrid_repair import (
    accept_edit,
    format_finding_detail,
    repair_targets,
    validate_patches,
)
from .hybrid_terms import alias_collisions, review_alias_collisions
import json
import logging
from pathlib import Path
from typing import Any

import yaml

from dich_truyen_agent.glossary import (
    _load_cjk_book_title,
    _load_glossary,
    _strip_leading_book_title_header,
    build_chapter_glossary_context,
    clear_glossary_caches,
    prepare_glossary_merge,
    validate_staged_glossary_consistency,
    write_chapter_glossary_context,
)
from dich_truyen_agent.models import (
    BookState,
    GlossaryContext,
    ChapterCatalog,
    OperationStatus,
    StageStatus,
    TranslationSettings,
)
from dich_truyen_agent.orchestrator.attempts import AttemptJournal
from dich_truyen_agent.orchestrator.graph import (
    _build_translation_prompt,
    _combine_error_text,
)
from dich_truyen_agent.orchestrator.hybrid_glossary import (
    PreWindowGlossaryMiner,
    append_rejected_candidates,
    extract_window_glossary_candidates,
    filter_batch,
    rare_name_candidates,
    is_chapter_in_mined_window,
    load_rejected_candidates,
    record_mined_window,
)
from dich_truyen_agent.orchestrator.hybrid_quality import (
    ChunkVerificationResult,
    canonicalize_glossary_orthography,
    check_glossary_adherence,
    clear_adherence_warning,
    is_scene_divider_line,
    normalize_chunk_quotes,
    normalize_hybrid_chunk0_header,
    normalize_scene_dividers,
    record_adherence_warning,
    replace_residual_multiword_rejected_aliases,
    split_chapter_into_semantic_chunks,
    strip_duplicate_continuation_header,
    verify_chunk_translation,
)
from dich_truyen_agent.orchestrator.models import (
    OrchestratorConfig,
    SUPPORTED_EASY_REVISIONS,
)
from dich_truyen_agent.orchestrator.quota import (
    UltraQuotaGuard,
    is_quota_exhaustion_error,
)
from dich_truyen_agent.orchestrator.runners import resolve_model_for_phase
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerCrashError,
    LlamaContextOverflowError,
    LlamaServerManager,
    LlamaServerRunner,
    LlamaServerUnavailableError,
    _format_style_block,
    legacy_prompt_tail,
)
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars
from dich_truyen_agent.orchestrator.tracer import ActivityTracer
from dich_truyen_agent.paths import find_project_root, workspace_paths
from dich_truyen_agent.storage import (
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
)
from dich_truyen_agent.text_norm import (
    normalize_cjk_punctuation,
    normalize_staged_chapter_header,
)
from dich_truyen_agent.workspace import (
    get_staging_paths,
    canonical_chapter_text,
    next_translation_work_item,
    promote_chapter_translation,
    recover_chapter_promotion,
    verify_staged_chapter,
)

MAX_CONSECUTIVE_LOCAL_CRASHES = 3
MAX_SURGICAL_BAD_LINES = 15
LOCAL_CHUNK_PREV_TAIL_CHARS = 1500
CHAPTER_PREV_TAIL_CHARS = 2500
ESCALATION_ROTATE_TOKENS = 120_000
_PAUSE_STATUSES = frozenset({"paused", "quota_wait_5h"})


def _ensure_hybrid_summary(summary: Any, engine: str) -> dict[str, Any]:
    hs = summary.hybrid_summary
    if not isinstance(hs, dict):
        hs = {}
        summary.hybrid_summary = hs
    hs.setdefault("engine", engine)
    hs.setdefault("engine_switches", [])
    hs.setdefault("local_chapters_promoted", {"single_shot": 0, "chunked": 0})
    hs.setdefault("local_chunks", {"total": 0, "repaired": 0, "escalated_to_agy": 0})
    hs.setdefault("local_surgical_repairs", {"attempted": 0, "succeeded": 0})
    hs.setdefault("glossary_adherence_warnings", 0)
    hs.setdefault(
        "agy_chapters_routed",
        {
            "seed": 0,
            "extreme_length": 0,
            "chunk_escalated": 0,
            "chapter_escalated": 0,
        },
    )
    hs.setdefault(
        "glossary_windows_mined",
        {
            "windows": 0,
            "candidates_sent": 0,
            "terms_accepted": 0,
            "candidates_rejected": 0,
            "warnings": 0,
        },
    )
    hs.setdefault("local_avg_decode_tok_per_s", 0.0)
    hs.setdefault("local_avg_wall_seconds", 0.0)
    hs.setdefault("local_total_completion_tokens", 0)
    hs.setdefault("local_total_prompt_tokens", 0)
    hs.setdefault("local_total_cached_tokens", 0)
    hs.setdefault("local_prompt_cache_hit_ratio", 0.0)
    hs.setdefault("cjk_logit_bias_tokens", 0)
    hs.setdefault("residual_alias_replacements", 0)
    return hs


def _format_glossary_yaml(ctx: Any) -> str:
    if not getattr(ctx, "terms", None):
        return ""
    payload = {
        term: {
            k: v
            for k, v in entry.model_dump(mode="json").items()
            if k != "source"
            and v is not None
            and v != []
            and not (k == "is_canonical" and v is False)
        }
        for term, entry in ctx.terms.items()
    }
    return yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)


def _format_local_glossary_compact(ctx: Any) -> str:
    terms = getattr(ctx, "terms", None)
    if not terms:
        return ""
    lines: list[str] = []
    for term, entry in terms.items():
        meta: list[str] = [str(entry.category)]
        if entry.narrator_pronoun:
            meta.append(f"ngôi kể: {entry.narrator_pronoun}")
        if entry.dialogue_pronouns:
            meta.append(f"thoại: {entry.dialogue_pronouns}")
        if entry.rejected_aliases:
            meta.append("cấm: " + ", ".join(entry.rejected_aliases))
        lines.append(f"- {term} => {entry.translation} ({'; '.join(meta)})")
    return "\n".join(lines)


def _apply_line_patches(text: str, patches: list[dict[str, Any]]) -> str:
    lines = text.splitlines()
    for p in patches:
        idx = int(p["line"]) - 1
        if 0 <= idx < len(lines):
            lines[idx] = str(p["text"])
    return "\n".join(lines)


def _is_adherence_acceptable(
    ver: ChunkVerificationResult, *, after_repair: bool = False
) -> bool:
    """Accept <=2 missing glossary terms (and residual unbalanced quotes only after repair), never rejected aliases."""
    core_ok = (
        ver.header_ok
        and ver.length_ratio_ok
        and ver.cjk_char_count == 0
        and ver.rejected_alias_count == 0
        and len(ver.missing_terms) <= 2
    )
    if after_repair:
        return core_ok
    return core_ok and not ver.quote_unbalanced


def _is_pause_stop(stop: dict[str, Any] | None) -> bool:
    return stop is not None and stop.get("status") in _PAUSE_STATUSES


@dataclass
class BalancedChapter:
    cid: int
    raw: str
    ctx: GlossaryContext
    style: dict[str, Any]
    tail: str = ""
    slot: int = 16384
    accepted: list[ChunkPlan] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    escalated: int = 0
    repaired: int = 0
    complete: bool = False
    normalized: list[str] = field(default_factory=list)

    @property
    def tone(self):
        return str(self.style.get("tone") or "")


@dataclass
class ChunkOutcome:
    action: str
    text: str = ""
    decision: QualityDecision | None = None
    stop: dict | None = None
    children: tuple[ChunkPlan, ChunkPlan] | None = None
    normalized: str = ""


def _initial_ranges(state: BalancedChapter, chunks: list[str]) -> list[ChunkPlan]:
    """Recover original offsets despite legacy joining of expanded paragraphs."""
    raw = state.raw
    markers = plan_ranges(raw, len(raw), chapter_id=state.cid)[0].markers
    plans = []
    start = 0
    consumed = 0
    for i, chunk in enumerate(chunks):
        consumed += len(chunk.replace("\n", ""))
        if i == len(chunks) - 1:
            end = len(raw)
        else:
            end = start
            left = len(chunk.replace("\n", ""))
            while left:
                left -= raw[end] != "\n"
                end += 1
            while end < len(raw) and raw[end] == "\n":
                end += 1
        if end > start:
            plans.append(
                ChunkPlan(
                    state.cid,
                    start,
                    end,
                    (len(plans),),
                    count_cjk_chars(raw[start:end]),
                    bool(plans),
                    "threshold",
                    tuple(m for m in markers if start <= m.start and m.end <= end),
                )
            )
        start = end
    if consumed != len(raw.replace("\n", "")):
        raise ValueError("invalid legacy split")
    rebuild_source(raw, plans)
    return plans


def _generation_failure(result: Any) -> bool:
    # Positive list: storage, journal, path, hash and unknown errors are fatal.
    return (getattr(result, "data", None) or {}).get("error_kind") in {
        "bad_header",
        "cjk_residue",
        "length_ratio",
        "glossary_and_alias",
        "glossary_proposal_conflict",
        "rejected_alias",
    } or result.reason.startswith(
        (
            "invalid staged proposals YAML syntax:",
            "staged translation file is empty or too short:",
        )
    )


def _blocked(reason: str, code: str = "hybrid_operation_failed") -> dict:
    return dict(
        status="blocked", phase="translate", error_code=code, error_message=reason
    )


class _Collision(Exception):
    pass


def _format_rejection_reason(decision: QualityDecision) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    for finding in decision.findings:
        if finding.severity != "FAIL":
            continue
        detail = format_finding_detail(finding)
        if finding.target_line is not None:
            item = f"{detail} (line {finding.target_line})"
        elif (
            finding.code in ("missing_scene_dividers", "extra_scene_dividers")
            and "expected" in finding.evidence
            and "actual" in finding.evidence
        ):
            item = (
                f"{detail} (expected={finding.evidence['expected']}, "
                f"actual={finding.evidence['actual']})"
            )
        else:
            item = detail
        if item not in seen:
            seen.add(item)
            parts.append(item)
        if len(parts) >= 15:
            break
    return "; ".join(parts) if parts else decision.reason


class _Rejected(Exception):
    def __init__(self, decision):
        self.decision = decision
        super().__init__(_format_rejection_reason(decision))


LOCAL_GLOSSARY_SUBBATCH_MAX = 40
LOCAL_GLOSSARY_MAX_TOKENS = 3072


class HybridTranslationPipeline:
    """Orchestrates hybrid translation combining loopback llama-server and agy."""

    def __init__(
        self,
        *,
        config: OrchestratorConfig,
        workspace_root: Path,
        run_dir: Path,
        tracer: ActivityTracer,
        journal: AttemptJournal,
        agy_runner: Any = None,
        quota_guard: UltraQuotaGuard | None = None,
        llama_manager: Any = None,
        llama_runner: Any = None,
        observer: Callable[..., None] | None = None,
        easy_monitor_runner: Any = None,
        streaming_qa_coordinator: Any = None,
        stage_hook: Any = None,
    ) -> None:
        self.observer = observer
        self.easy_monitor_runner = easy_monitor_runner
        self.streaming_qa_coordinator = streaming_qa_coordinator
        self.stage_hook = stage_hook
        self._benchmark_prompt: Callable | None = None
        self._prompt_meta: dict = {}
        self.config = config
        self.balanced = config.hybrid_quality_profile == "balanced"
        self.easy = config.hybrid_quality_profile == "easy"
        self._prev_easy_was_note = False
        self._state: BalancedChapter | None = None
        self._part: ChunkPlan | None = None
        self._attempt = 1
        self._attempt_id = ""
        self._slot = None
        self.workspace_root = Path(workspace_root)
        self.paths = workspace_paths(
            self.workspace_root.parent, self.workspace_root.name
        )
        self.run_dir = Path(run_dir)
        self.tracer = tracer
        self.journal = journal
        self.agy_runner = agy_runner
        self.quota_guard = quota_guard
        self._custom_llama_manager = llama_manager is not None
        self.llama_manager = llama_manager or LlamaServerManager(
            base_url=config.llama_url,
            llama_bin=config.llama_bin,
            llama_model=config.llama_model,
            llama_mtp_model=config.llama_mtp_model,
            mtp_disabled=config.llama_mtp_disabled,
            mtp_model_explicit=getattr(config, "llama_mtp_model_explicit", False),
            llama_lora=config.llama_lora,
            n_cpu_moe=config.llama_n_cpu_moe,
            autostart=config.llama_autostart,
            log_path=self.run_dir / "harness" / "llama_server.log",
        )
        self.llama_runner = llama_runner or LlamaServerRunner(
            base_url=config.llama_url,
            timeout_seconds=float(config.translation_timeout_seconds),
            llama_model=config.llama_model,
        )
        self._llama_started = False
        self._consecutive_crashes = 0
        self._esc_session: Any = None
        self._esc_context_tokens = 0
        self._esc_session_turns = 0
        self._mining_session_owner: PreWindowGlossaryMiner | None = None
        self._decode_samples: list[float] = []
        self._wall_samples: list[float] = []
        self._chapters_log = self.run_dir / "hybrid-chapters.jsonl"
        self.hs = _ensure_hybrid_summary(self.tracer.summary, "hybrid")
        self.hs["engine"] = "hybrid"

    def _load_style_data(self) -> dict[str, Any]:
        if not self.paths.style.is_file():
            return {"name": "general", "tone": "neutral"}
        loaded = yaml.safe_load(self.paths.style.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {"name": "general", "tone": ""}

    def _attempt_limit(self) -> int:
        return max(self.config.max_chapter_attempts, 3) + 1

    def _reserve_attempt(self, chapter_id: int) -> dict[str, Any] | None:
        try:
            reserved = self.journal.reserve(
                self.config.run_id,
                f"chapter_{chapter_id}",
                limit=self._attempt_limit(),
            )
            if self.balanced:
                self._attempt = reserved
                self._attempt_id = str(uuid4())
            return None
        except RuntimeError as exc:
            return {
                "status": "blocked",
                "phase": "translate",
                "error_message": str(exc),
            }

    def _release_attempt(self, chapter_id: int) -> None:
        self.journal.release(self.config.run_id, f"chapter_{chapter_id}")

    def _ensure_llama_started(self) -> dict[str, Any] | None:
        if self._llama_started:
            return None
        if not self._custom_llama_manager:
            from .runners.llama_server import check_local_runtime_readiness

            readiness = check_local_runtime_readiness(
                self.llama_manager, workspace_hint=str(self.workspace_root)
            )
            if not readiness["ok"]:
                return {
                    "status": "paused",
                    "phase": "translate",
                    "error_code": readiness["error_code"],
                    "error_message": readiness["message"],
                }
        try:
            self.llama_manager.start()
            self._llama_started = True
            return None
        except (LlamaServerUnavailableError, LlamaServerCrashError) as exc:
            if not self._custom_llama_manager:
                from .runners.llama_server import (
                    _tail_log_line,
                    format_local_runtime_remediation,
                )

                tail = _tail_log_line(self.llama_manager.log_path)
                detail = f"{exc} | log: {tail}" if tail else str(exc)
                return {
                    "status": "paused",
                    "phase": "translate",
                    "error_code": "local_runtime_remediation_required",
                    "error_message": format_local_runtime_remediation(
                        "server_unreachable_or_start_failed",
                        detail,
                        workspace_hint=str(self.workspace_root),
                    ),
                }
            if isinstance(exc, LlamaServerUnavailableError):
                return {
                    "status": "blocked",
                    "phase": "translate",
                    "error_code": "llama_server_unavailable",
                    "error_message": str(exc),
                }
            return {
                "status": "paused",
                "phase": "translate",
                "error_code": "llama_server_repeated_crash",
                "error_message": str(exc),
            }

    def _check_agy_quota(self, phase: str, model: str | None) -> dict[str, Any] | None:
        if self.quota_guard is None:
            return None
        snapshot = self.quota_guard.probe()
        self.tracer.record_quota_snapshot(snapshot)
        decision = self.quota_guard.evaluate(snapshot, model=model)
        if decision.action == "proceed":
            return None
        reset_iso = decision.reset_time.isoformat() if decision.reset_time else None
        status = "quota_wait_5h" if decision.action == "wait_5h" else "paused"
        return {
            "status": status,
            "phase": phase,
            "error_code": decision.error_code,
            "error_message": decision.reason,
            "quota_reset_at": reset_iso,
            "quota_pause_reason": decision.reason,
        }

    def _handle_reactive_quota_error(
        self, phase: str, res: Any, *, model: str | None = None
    ) -> dict[str, Any] | None:
        detail = _combine_error_text(res)
        if not is_quota_exhaustion_error(detail):
            return None
        gate = self._check_agy_quota(phase, model)
        if gate is not None:
            return gate
        reason = f"Quota/rate-limit error during {phase}: {detail}"
        return {
            "status": "quota_wait_5h" if self.config.quota_auto_wait_5h else "paused",
            "phase": phase,
            "error_code": "quota_5h_floor",
            "error_message": reason,
            "quota_reset_at": None,
            "quota_pause_reason": reason,
        }

    def _close_aux_sessions(self) -> None:
        if self._esc_session is not None:
            try:
                self._esc_session.close()
            except Exception:
                pass
            self._esc_session = None
            self._esc_context_tokens = 0
            self._esc_session_turns = 0
        if self._mining_session_owner is not None:
            self._mining_session_owner.close()
            self._mining_session_owner = None

    def _record_local_invocation(
        self,
        *,
        chapter_id: int,
        subphase: str,
        res: Any,
        status: str = "completed",
        failure_reason: str | None = None,
    ) -> dict[str, Any] | None:
        if res is not None:
            if res.decode_tok_per_s > 0:
                self._decode_samples.append(res.decode_tok_per_s)
            if res.wall_seconds > 0:
                self._wall_samples.append(res.wall_seconds)
            self.hs["local_total_completion_tokens"] += int(res.completion_tokens or 0)
            prompt_tok = int(getattr(res, "prompt_tokens", 0) or 0)
            cached_tok = int(getattr(res, "cached_tokens", 0) or 0)
            self.hs["local_total_prompt_tokens"] += prompt_tok
            self.hs["local_total_cached_tokens"] += cached_tok
            total_prompt = self.hs["local_total_prompt_tokens"]
            if total_prompt > 0:
                self.hs["local_prompt_cache_hit_ratio"] = round(
                    self.hs["local_total_cached_tokens"] / total_prompt, 4
                )
            bias_count = int(
                getattr(self.llama_runner, "cjk_logit_bias_tokens", 0) or 0
            )
            if bias_count > 0:
                self.hs["cjk_logit_bias_tokens"] = bias_count
            if self._decode_samples:
                self.hs["local_avg_decode_tok_per_s"] = round(
                    sum(self._decode_samples) / len(self._decode_samples), 2
                )
            if self._wall_samples:
                self.hs["local_avg_wall_seconds"] = round(
                    sum(self._wall_samples) / len(self._wall_samples), 2
                )
        inv: dict[str, Any] = {
            "phase": "chapter_translation",
            "subphase": subphase,
            "backend": "llama_server",
            "chapter_id": chapter_id,
            "status": status,
        }
        if res is not None:
            inv["duration_seconds"] = res.wall_seconds
            inv["usage"] = {
                "input_tokens": res.prompt_tokens,
                "output_tokens": res.completion_tokens,
                "cache_read_tokens": getattr(res, "cached_tokens", None),
                "total_tokens": res.prompt_tokens + res.completion_tokens,
            }
        if failure_reason:
            inv["failure_reason"] = failure_reason
        self._tag_invocation(inv, res)
        if self.observer:
            self.observer("call", self, inv=inv, res=res)
        self.tracer.record_invocation(inv)
        return inv

    def _record_agy_invocation(
        self,
        phase: str,
        res: Any,
        *,
        model: str | None = None,
        chapter_id: int | None = None,
        attempt: int | None = None,
        status: str | None = None,
        failure_reason: str | None = None,
    ) -> dict[str, Any] | None:
        if res is None:
            return
        res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
        is_failed = (
            getattr(res, "timed_out", False)
            or getattr(res, "cancelled", False)
            or getattr(res, "exit_code", 0) not in (None, 0)
            or res_data.get("status") == "ERROR"
        )
        inv: dict[str, Any] = {
            "phase": phase,
            "backend": "agy",
            "status": status or ("failed" if is_failed else "completed"),
        }
        if chapter_id is not None:
            inv["chapter_id"] = chapter_id
        if attempt is not None:
            inv["attempt"] = attempt
        if model is not None:
            inv["model"] = model
        reason = failure_reason
        if reason is None and is_failed:
            reason = getattr(res, "failure_detail", None) or res_data.get("error")
        if isinstance(reason, str) and reason.strip():
            inv["failure_reason"] = reason
        if res_data.get("conversation_id"):
            inv["conversation_id"] = res_data["conversation_id"]
        if isinstance(res_data.get("usage"), dict) and res_data["usage"]:
            inv["usage"] = res_data["usage"]
        if "step_count" in res_data:
            inv["step_count"] = res_data["step_count"]
        if (
            isinstance(res_data.get("llm_call_count"), int)
            and not isinstance(res_data.get("llm_call_count"), bool)
            and res_data["llm_call_count"] > 0
        ):
            inv["llm_call_count"] = res_data["llm_call_count"]
        if isinstance(res_data.get("context_tokens"), int) and not isinstance(
            res_data.get("context_tokens"), bool
        ):
            inv["context_tokens"] = res_data["context_tokens"]
        if "delta_duration_seconds" in res_data:
            inv["duration_seconds"] = res_data["delta_duration_seconds"]
        elif getattr(res, "started_at", None) and getattr(res, "ended_at", None):
            inv["duration_seconds"] = round(
                max(0.0, (res.ended_at - res.started_at).total_seconds()), 3
            )
        self._tag_invocation(inv, res)
        if self.observer:
            self.observer("call", self, inv=inv)
        self.tracer.record_invocation(inv)
        return inv

    def _postprocess_chunk_text(
        self,
        text: str,
        *,
        chapter_id: int,
        is_continuation: bool,
        ctx: Any,
        raw_text: str = "",
    ) -> str:
        cleaned = (
            strip_duplicate_continuation_header(text)
            if is_continuation
            else normalize_hybrid_chunk0_header(text, chapter_id)
        )
        if raw_text:
            cleaned = normalize_scene_dividers(raw_text, cleaned)
        cleaned = normalize_cjk_punctuation(cleaned)
        cleaned = normalize_chunk_quotes(cleaned)
        cleaned = canonicalize_glossary_orthography(cleaned, ctx)
        return cleaned

    def _append_chapter_log(self, entry: dict[str, Any]) -> None:
        self._chapters_log.parent.mkdir(parents=True, exist_ok=True)
        with self._chapters_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _call_local_with_crash_breaker(
        self, fn: Any, *, balanced_step: str | None = None
    ) -> tuple[Any, dict[str, Any] | None]:
        restarted = False
        while True:
            try:
                return fn(), None
            except LlamaServerCrashError as exc:
                if balanced_step:
                    self._failed_local_call(balanced_step, "error")
                if self.observer and not balanced_step:
                    self.observer("crash", self)
                self._consecutive_crashes += 1
                if self._consecutive_crashes >= MAX_CONSECUTIVE_LOCAL_CRASHES:
                    return None, {
                        "status": "paused",
                        "phase": "translate",
                        "error_code": "llama_server_repeated_crash",
                        "error_message": (
                            f"llama-server crashed {self._consecutive_crashes} consecutive times: {exc}"
                        ),
                    }
                if restarted:
                    return None, {
                        "status": "paused",
                        "phase": "translate",
                        "error_code": "llama_server_repeated_crash",
                        "error_message": f"llama-server crashed again after restart: {exc}",
                    }
                restarted = True
                try:
                    self.llama_manager.restart()
                    if balanced_step in ("repair", "post_agy_repair"):
                        # A sent patch consumes this route's one allowed edit.
                        return None, None
                except LlamaServerUnavailableError as u_exc:
                    self._llama_started = False
                    return None, {
                        "status": "blocked",
                        "phase": "translate",
                        "error_code": "llama_server_unavailable",
                        "error_message": str(u_exc),
                    }
                except LlamaServerCrashError as r_exc:
                    self._llama_started = False
                    self._consecutive_crashes += 1
                    return None, {
                        "status": "paused",
                        "phase": "translate",
                        "error_code": "llama_server_repeated_crash",
                        "error_message": f"llama-server restart failed: {r_exc}",
                    }

    def _get_escalation_session(self) -> Any:
        if (
            self._esc_session is not None
            and self._esc_context_tokens >= ESCALATION_ROTATE_TOKENS
        ):
            self._esc_session.close()
            self._esc_session = None
            self._esc_context_tokens = 0
            self._esc_session_turns = 0
        if self._esc_session is None:
            model = self.config.translation_model or "gemini-helium-medium"
            self._esc_session = self.agy_runner.open_translation_session(
                workspace=self.workspace_root,
                model=model,
                run_id=self.config.run_id,
                timeout_seconds=self.config.translation_timeout_seconds,
            )
            self._esc_context_tokens = 0
            self._esc_session_turns = 0
        return self._esc_session

    def _escalate_chunk_to_agy(
        self,
        *,
        chapter_id: int,
        chunk_idx: int,
        raw_chunk: str,
        glossary_yaml: str,
        prev_tail_text: str,
        is_continuation: bool,
        style_data: dict[str, Any] | None = None,
        invocation: dict | None = None,
    ) -> tuple[str | None, dict[str, Any] | None]:
        if self.agy_runner is None or not hasattr(
            self.agy_runner, "open_translation_session"
        ):
            return None, None
        model = self.config.translation_model or "gemini-helium-medium"
        q_stop = self._check_agy_quota("translate", self.config.translation_model)
        if q_stop is not None:
            return None, q_stop
        out_txt = (
            self.run_dir
            / "staging"
            / f"chuong-{chapter_id:04d}-chunk-{chunk_idx:02d}-staged.txt"
        )
        out_txt.parent.mkdir(parents=True, exist_ok=True)
        out_txt.unlink(missing_ok=True)
        heading_rule = (
            "Không lặp lại tiêu đề chương."
            if is_continuation
            else f"Dòng 1 bắt buộc `# Chương {chapter_id}: <Tiêu đề Hán-Việt>`, dòng 2 để trống."
        )
        session = self._get_escalation_session()
        is_first_turn = self._esc_session_turns == 0
        self._esc_session_turns += 1
        if is_first_turn:
            effective_style = (
                style_data if style_data is not None else self._load_style_data()
            )
            style_block = _format_style_block(effective_style)
            craft_section = (
                f"{style_block}\n\n"
                "QUY TẮC TYPOGRAPHY & CHẤT LƯỢNG BẮT BUỘC:\n"
                "- Đầy đủ dấu tiếng Việt; KHÔNG sót chữ Hán, KHÔNG chú thích song ngữ, KHÔNG rò rỉ từ tiếng Anh.\n"
                '- Dùng dấu ngoặc kép cong `“...”` cân bằng (không dùng ngoặc thẳng `"` hay ngoặc góc CJK `「」`/`『』`).\n'
                "- Tuân thủ nghiêm ngặt glossary, `narrator_pronoun`, `dialogue_pronouns`; TUYỆT ĐỐI cấm dùng `rejected_aliases`.\n"
                "- Nếu tone cổ trang/tiên hiệp: cấm dùng đại từ hiện đại (tôi, chúng tôi, bọn tôi, anh ấy, cô ấy, anh ta, cô ta, cậu ta, cậu ấy).\n\n"
            )
        else:
            craft_section = (
                "Nhắc nhanh (warm turn): giữ nguyên style/craft đã nạp ở Turn 1 — đầy đủ dấu tiếng Việt, "
                "0 chữ Hán, ngoặc kép cong `“...”` cân bằng, đúng glossary/`narrator_pronoun`/`dialogue_pronouns`, "
                "cấm `rejected_aliases` và đại từ hiện đại nếu truyện cổ trang.\n\n"
            )
        prompt = (
            "[CHUNK ESCALATION]\n"
            f"{craft_section}"
            f"Dịch đoạn {chunk_idx + 1} của chương {chapter_id}. {heading_rule}\n"
            f"Ghi bản dịch thuần tiếng Việt vào:\noutput_txt: {out_txt.resolve()}\n\n"
            f"Glossary:\n```yaml\n{glossary_yaml}\n```\n\n"
            f"Prev tail:\n{prev_tail_text}\n\n"
            f"Raw chunk:\n{raw_chunk}\n"
        )
        res = session.send_turn(
            prompt, timeout_seconds=self.config.translation_timeout_seconds
        )
        res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
        ctx = res_data.get("context_tokens")
        if isinstance(ctx, int) and not isinstance(ctx, bool):
            self._esc_context_tokens = ctx
        turn_failed = (
            getattr(res, "exit_code", 0) not in (None, 0)
            or getattr(res, "timed_out", False)
            or getattr(res, "cancelled", False)
            or (self.balanced and res_data.get("status") == "ERROR")
        )
        file_exists = out_txt.is_file()
        text = ""
        if not turn_failed and file_exists:
            text = out_txt.read_text(encoding="utf-8")
        out_txt.unlink(missing_ok=True)
        failed = turn_failed or not file_exists or not text.strip()
        rq_stop = (
            self._handle_reactive_quota_error("translate", res, model=model)
            if turn_failed
            else None
        )
        recorded = self._record_agy_invocation(
            "chunk_escalation",
            res,
            model=model,
            chapter_id=chapter_id,
            status=(
                "quota_exhausted"
                if rq_stop is not None
                else ("failed" if failed else "completed")
            ),
            failure_reason=_combine_error_text(res) if turn_failed else None,
        )
        if invocation is not None and recorded:
            invocation.update(recorded)
        if failed:
            if self._esc_session is not None:
                try:
                    self._esc_session.close()
                except Exception:
                    pass
                self._esc_session = None
                self._esc_context_tokens = 0
                self._esc_session_turns = 0
            return None, rq_stop
        return text, None

    def _whole_pause_path(self, cid: int) -> Path:
        return self.run_dir / f"balanced-whole-{cid}.json"

    def _save_whole_pause(self, route: str, attempt: int) -> None:
        state = self._state
        atomic_write_text(
            self._whole_pause_path(state.cid),
            json.dumps(
                dict(
                    revision=self.config.hybrid_quality_revision,
                    route=route,
                    attempt=attempt,
                    source_sha256=sha256(state.raw.encode()).hexdigest(),
                    consumed=self.journal.get_attempts(
                        self.config.run_id, f"chapter_{state.cid}"
                    ),
                )
            ),
        )

    def _load_whole_pause(self, cid: int, raw: str) -> tuple[str, int] | None:
        path = self._whole_pause_path(cid)
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(data, dict)
            or data.get("revision") != self.config.hybrid_quality_revision
            or data.get("source_sha256") != sha256(raw.encode()).hexdigest()
            or data.get("route") not in ("seed", "extreme", "fallback")
            or type(data.get("attempt")) is not int
            or not 1 <= data["attempt"] <= self.config.max_chapter_attempts
            or data.get("consumed")
            != self.journal.get_attempts(self.config.run_id, f"chapter_{cid}")
        ):
            raise ValueError("invalid balanced whole chapter resume checkpoint")
        return data["route"], data["attempt"]

    def _translate_full_chapter_via_agy(
        self,
        *,
        chapter_id: int,
        work_data: dict[str, Any],
        is_seed: bool,
        is_extreme: bool,
        resume_attempt: int | None = None,
        snapshot_interval: int = 50,
    ) -> tuple[bool, dict[str, Any] | None]:
        if self.observer:
            self.observer("whole_agy", self, chapter=chapter_id)
        if self.balanced:
            self._check_previous_collision(self._state)
        if self.agy_runner is None:
            return False, {
                "status": "blocked",
                "phase": "translate",
                "error_message": f"agy runner unavailable for chapter {chapter_id} escalation",
            }
        project_root = find_project_root(self.workspace_root)
        glossary_ctx_path = work_data.get("glossary_context_path")
        raw_path_str = work_data.get("raw_path")
        if not glossary_ctx_path and raw_path_str and Path(raw_path_str).is_file():
            glossary_ctx_path = str(
                write_chapter_glossary_context(
                    self.workspace_root, chapter_id, Path(raw_path_str)
                )
            )
        work_for_prompt = dict(work_data)
        if glossary_ctx_path:
            work_for_prompt["glossary_context_path"] = glossary_ctx_path
        route = "seed" if is_seed else "extreme" if is_extreme else "fallback"
        start_attempt = resume_attempt or (
            1 if (is_seed or is_extreme or self.config.max_chapter_attempts <= 1) else 2
        )
        last_err: str | None = None
        for attempt in range(start_attempt, self.config.max_chapter_attempts + 1):
            model = resolve_model_for_phase(
                "chapter_translation",
                global_model=self.config.global_model,
                translation_model=self.config.translation_model,
                escalation_model=self.config.escalation_model,
                fallback_model=self.config.fallback_model,
                chapter_id=chapter_id,
                attempt=attempt,
                seed_chapters=self.config.seed_chapters,
            )
            staged_txt, staged_yaml = get_staging_paths(
                self.paths, chapter_id, run_id=self.config.run_id, attempt=attempt
            )
            recovered_before = False
            if self.stage_hook is not None:
                try:
                    pre_action = self.stage_hook.before_attempt(
                        self.paths,
                        run_id=self.config.run_id,
                        chapter_id=chapter_id,
                        attempt=attempt,
                        staged_txt=staged_txt,
                        staged_yaml=staged_yaml,
                    )
                    recovered_before = pre_action == "recovered"
                except Exception as exc:
                    return False, _blocked(
                        str(exc), "staging_recovery_reconciliation_required"
                    )
            if recovered_before:
                res = None
                turn_ok = True
            else:
                q_stop = self._check_agy_quota("translate", model)
                if q_stop is not None:
                    if self.balanced and _is_pause_stop(q_stop):
                        self._save_whole_pause(route, attempt)
                    return False, q_stop
                reserve_err = self._reserve_attempt(chapter_id)
                if reserve_err is not None:
                    return False, reserve_err
                if self.balanced and resume_attempt is not None:
                    self._whole_pause_path(chapter_id).unlink(missing_ok=True)
                    resume_attempt = None
                staged_txt.parent.mkdir(parents=True, exist_ok=True)
                staged_txt.unlink(missing_ok=True)
                staged_yaml.unlink(missing_ok=True)
                prompt = _build_translation_prompt(
                    project_root=project_root,
                    chapter_id=chapter_id,
                    work_data=work_for_prompt,
                    staged_txt=staged_txt,
                    staged_yaml=staged_yaml,
                    include_persona=True,
                    last_err=last_err,
                )
                if hasattr(self.agy_runner, "open_translation_session"):
                    on_event = (
                        self.stage_hook.prepare_turn(
                            self.paths,
                            run_id=self.config.run_id,
                            chapter_id=chapter_id,
                            attempt=attempt,
                            worker_cwd=project_root,
                        )
                        if self.stage_hook is not None
                        else None
                    )
                    sess_kwargs: dict[str, Any] = {
                        "workspace": self.workspace_root,
                        "model": model,
                        "run_id": self.config.run_id,
                        "timeout_seconds": self.config.translation_timeout_seconds,
                    }
                    if on_event is not None:
                        sess_kwargs["on_event"] = on_event
                    sess = self.agy_runner.open_translation_session(**sess_kwargs)
                    try:
                        res = sess.send_turn(
                            prompt,
                            timeout_seconds=self.config.translation_timeout_seconds,
                        )
                    finally:
                        sess.close()
                else:
                    res = self.agy_runner.run_phase(
                        phase="chapter_translation",
                        workspace=self.workspace_root,
                        prompt=prompt,
                        model=model,
                        timeout_seconds=self.config.translation_timeout_seconds,
                    )
                turn_ok = (
                    getattr(res, "exit_code", 0) == 0
                    and not getattr(res, "timed_out", False)
                    and not getattr(res, "cancelled", False)
                )
                if (
                    self.balanced
                    and isinstance(getattr(res, "data", None), dict)
                    and res.data.get("status") == "ERROR"
                ):
                    turn_ok = False
                if self.stage_hook is not None:
                    rq_preview = (
                        is_quota_exhaustion_error(_combine_error_text(res))
                        if not turn_ok
                        else False
                    )
                    try:
                        self.stage_hook.after_turn(
                            res,
                            run_id=self.config.run_id,
                            chapter_id=chapter_id,
                            attempt=attempt,
                            quota_exhausted=rq_preview,
                            model=model,
                        )
                    except Exception as exc:
                        return False, _blocked(
                            str(exc), "staging_recovery_reconciliation_required"
                        )
            if turn_ok and staged_txt.is_file():
                record = None
                if self.balanced:
                    try:
                        record = self._prepare_quality_record(
                            chapter_id,
                            self._state.raw,
                            staged_txt.read_text(encoding="utf-8"),
                        )
                    except (_Rejected, _Collision, OSError, UnicodeError) as exc:
                        last_err = str(exc)
                        inv = self._record_agy_invocation(
                            "chapter_translation",
                            res,
                            model=model,
                            chapter_id=chapter_id,
                            attempt=attempt,
                            status="verify_failed",
                            failure_reason=last_err,
                        )
                        self._event(
                            route,
                            "translate",
                            getattr(exc, "decision", None),
                            inv=inv,
                            action="retry" if isinstance(exc, _Rejected) else "block",
                        )
                        if not isinstance(exc, _Rejected):
                            raise
                        continue
                try:
                    prom = promote_chapter_translation(
                        self.workspace_root,
                        chapter_id,
                        run_id=self.config.run_id,
                        attempt=attempt,
                        staged_txt_path=staged_txt,
                        staged_yaml_path=staged_yaml,
                        snapshot_interval=snapshot_interval,
                        **({"quality_record": record} if record else {}),
                    )
                except Exception as exc:
                    if self.balanced:
                        inv = self._record_agy_invocation(
                            "chapter_translation",
                            res,
                            model=model,
                            chapter_id=chapter_id,
                            attempt=attempt,
                            status="promote_failed",
                            failure_reason=str(exc),
                        )
                        self._event(route, "translate", inv=inv, action="block")
                    raise
                if prom.status is OperationStatus.OK:
                    if not self.balanced:
                        clear_adherence_warning(self.workspace_root, chapter_id)
                    inv = self._record_agy_invocation(
                        "chapter_translation",
                        res,
                        model=model,
                        chapter_id=chapter_id,
                        attempt=attempt,
                        status="promoted",
                    )
                    if self.balanced:
                        self._event(
                            route,
                            "translate",
                            inv=inv,
                            action="promote",
                            accepted_with_warning=bool(record.findings),
                        )
                    return True, None
                last_err = prom.reason
                if self.stage_hook is not None:
                    self.stage_hook.record_cause(
                        chapter_id,
                        "ladder",
                        "agy_promote_failed",
                        attempt=attempt,
                        model=model,
                    )
                inv = self._record_agy_invocation(
                    "chapter_translation",
                    res,
                    model=model,
                    chapter_id=chapter_id,
                    attempt=attempt,
                    status="promote_failed",
                    failure_reason=prom.reason,
                )
                if self.balanced:
                    self._event(route, "translate", inv=inv, action="reject")
                    if not _generation_failure(prom):
                        return False, _blocked(prom.reason)
            else:
                err_detail = _combine_error_text(res)
                rq_stop = (
                    self._handle_reactive_quota_error("translate", res, model=model)
                    if not turn_ok
                    else None
                )
                if rq_stop is not None:
                    inv = self._record_agy_invocation(
                        "chapter_translation",
                        res,
                        model=model,
                        chapter_id=chapter_id,
                        attempt=attempt,
                        status="quota_exhausted",
                        failure_reason=err_detail,
                    )
                    if self.balanced:
                        self._event(route, "translate", inv=inv)
                    self._release_attempt(chapter_id)
                    if self.balanced:
                        self._save_whole_pause(route, attempt)
                    return False, rq_stop
                last_err = err_detail or (
                    "staged translation file missing" if turn_ok else "turn failed"
                )
                if self.stage_hook is not None:
                    self.stage_hook.record_cause(
                        chapter_id,
                        "ladder",
                        "agy_staging_missing" if turn_ok else "agy_turn_failed",
                        attempt=attempt,
                        model=model,
                    )
                inv = self._record_agy_invocation(
                    "chapter_translation",
                    res,
                    model=model,
                    chapter_id=chapter_id,
                    attempt=attempt,
                    status="failed",
                    failure_reason=last_err,
                )
                if self.balanced:
                    self._event(route, "translate", inv=inv)
        return False, {
            "status": "blocked",
            "phase": "translate",
            "error_message": f"chapter {chapter_id} failed all agy fallback attempts",
        }

    def _maybe_mine_window(
        self, catalog: ChapterCatalog, bstate: BookState, current_cid: int
    ) -> dict[str, Any] | None:
        if self.easy:
            if not self._maybe_mine_easy_cloud_window(catalog, bstate, current_cid):
                self._maybe_mine_local_window(catalog, bstate, current_cid)
            return None
        if self.config.hybrid_glossary_mode != "agy":
            return None
        if is_chapter_in_mined_window(self.run_dir, current_cid):
            return None
        q_stop = self._check_agy_quota("translate", self.config.translation_model)
        if q_stop is not None:
            return q_stop
        if self.agy_runner is None or not hasattr(
            self.agy_runner, "open_translation_session"
        ):
            return None

        state_by_id = {c.chapter_id: c for c in bstate.chapters}
        window_ids: list[int] = []
        window_paths: list[Path] = []
        for ch in catalog.chapters:
            if ch.chapter_id < current_cid:
                continue
            if (
                self.config.seed_chapters > 0
                and ch.chapter_id <= self.config.seed_chapters
            ):
                continue
            st = state_by_id.get(ch.chapter_id)
            if st and st.translation.status is StageStatus.COMPLETED:
                continue
            raw_p = self.paths.raw / ch.raw_filename
            if not raw_p.is_file():
                break
            try:
                if (
                    self.config.hybrid_max_local_cjk > 0
                    and count_cjk_chars(raw_p.read_text(encoding="utf-8"))
                    > self.config.hybrid_max_local_cjk
                ):
                    continue
            except OSError:
                break
            window_ids.append(ch.chapter_id)
            window_paths.append(raw_p)
            if len(window_ids) >= self.config.hybrid_glossary_window_chapters:
                break

        if not window_ids:
            return None
        model = self.config.translation_model or "gemini-helium-medium"

        def _on_mining_turn(res: Any, m: str = model) -> None:
            detail = _combine_error_text(res)
            is_failed = (
                getattr(res, "timed_out", False)
                or getattr(res, "cancelled", False)
                or getattr(res, "exit_code", 0) not in (None, 0)
                or (
                    isinstance(getattr(res, "data", None), dict)
                    and res.data.get("status") == "ERROR"
                )
            )
            status = (
                "quota_exhausted"
                if is_failed and is_quota_exhaustion_error(detail)
                else None
            )
            self._record_agy_invocation("glossary_mining", res, model=m, status=status)

        if self._mining_session_owner is None:
            self._mining_session_owner = PreWindowGlossaryMiner(
                workspace_root=self.workspace_root,
                run_dir=self.run_dir,
                model=model,
                session_factory=lambda: self.agy_runner.open_translation_session(
                    workspace=self.workspace_root,
                    model=model,
                    run_id=self.config.run_id,
                    timeout_seconds=min(600, self.config.translation_timeout_seconds),
                ),
                batch_size=self.config.hybrid_glossary_batch_candidates,
                on_turn_result=_on_mining_turn,
                balanced=self.balanced and self._benchmark_prompt is None,
            )
        stats = self._mining_session_owner.mine_window(
            chapter_ids=window_ids, raw_paths=window_paths
        )
        if self._mining_session_owner.last_quota_error:
            gate = self._check_agy_quota("translate", model)
            if gate is not None:
                return gate
            reason = (
                f"Quota/rate-limit error during glossary_mining: "
                f"{self._mining_session_owner.last_quota_error}"
            )
            return {
                "status": "quota_wait_5h"
                if self.config.quota_auto_wait_5h
                else "paused",
                "phase": "translate",
                "error_code": "quota_5h_floor",
                "error_message": reason,
                "quota_reset_at": None,
                "quota_pause_reason": reason,
            }
        record_mined_window(self.run_dir, window_ids[0], window_ids[-1], stats)
        gm = self.hs["glossary_windows_mined"]
        gm["windows"] += 1
        for key, value in stats.items():
            gm[key] = gm.get(key, 0) + value
        return None

    def _excluded_book_title_terms(self) -> set[str]:
        title = _load_cjk_book_title(self.workspace_root)
        return {title} if title else set()

    def _maybe_mine_easy_cloud_window(
        self, catalog: ChapterCatalog, bstate: BookState, current_cid: int
    ) -> bool:
        """Mine easy-mode glossary terms via a single read-only zero-tool cloud JSON turn.

        Returns True when handled (already mined, empty batch, or succeeded).
        Returns False to trigger seamless fallback to local glossary mining.
        """
        if is_chapter_in_mined_window(self.run_dir, current_cid):
            return True
        if self.agy_runner is None or not hasattr(
            self.agy_runner, "open_translation_session"
        ):
            return False
        model = self.config.translation_model or "gemini-helium-medium"
        if self._check_agy_quota("translate", model) is not None:
            return False

        state_by_id = {c.chapter_id: c for c in bstate.chapters}
        window_ids: list[int] = []
        window_texts: list[str] = []
        for ch in catalog.chapters:
            if ch.chapter_id < current_cid:
                continue
            if (
                self.config.seed_chapters > 0
                and ch.chapter_id <= self.config.seed_chapters
            ):
                continue
            st = state_by_id.get(ch.chapter_id)
            if st and st.translation.status is StageStatus.COMPLETED:
                continue
            raw_p = self.paths.raw / ch.raw_filename
            if not raw_p.is_file():
                break
            try:
                raw_content = raw_p.read_text(encoding="utf-8")
            except OSError:
                break
            window_ids.append(ch.chapter_id)
            window_texts.append(raw_content)
            if len(window_ids) >= self.config.hybrid_glossary_window_chapters:
                break
        if not window_ids:
            return True

        from dich_truyen_agent.models import GlossaryTerm
        from dich_truyen_agent.orchestrator.runners.llama_server import (
            _extract_json_object,
        )
        from dich_truyen_agent.text_norm import EAST_ASIAN_SCRIPT_RE

        try:
            glossary = _load_glossary(self.paths)
            rejected_existing = load_rejected_candidates(self.workspace_root)
            title_terms = self._excluded_book_title_terms()
            cjk_title = next(iter(title_terms), None)
            clean_window_texts = [
                _strip_leading_book_title_header(t, cjk_title) for t in window_texts
            ]
            cands = extract_window_glossary_candidates(
                clean_window_texts,
                existing_terms=set(glossary.terms.keys()) | title_terms,
                rejected_terms=rejected_existing,
            )
            batch = cands[: self.config.hybrid_glossary_batch_candidates]
            stats = {
                "candidates_sent": len(batch),
                "terms_accepted": 0,
                "candidates_rejected": 0,
            }
            if not batch:
                record_mined_window(self.run_dir, window_ids[0], window_ids[-1], stats)
                gm = self.hs["glossary_windows_mined"]
                gm["windows"] += 1
                for key, value in stats.items():
                    gm[key] = gm.get(key, 0) + value
                return True

            cand_chars = {
                ch
                for c in batch
                for ch in str(c.term or "")
                if "\u4e00" <= ch <= "\u9fff"
            }
            glossary_items = list(glossary.terms.items())
            matched = [
                (k, v) for k, v in glossary_items if any(ch in k for ch in cand_chars)
            ]
            selected = matched[-30:] if matched else glossary_items[-15:]
            existing_excerpt = "\n".join(
                f"- {k} => {v.translation}" for k, v in selected
            )
            style_tone = str(self._load_style_data().get("tone") or "").strip().lower()
            tone_note = (
                "Tone cổ trang/tiên hiệp: CHỈ dùng đại từ cổ trang "
                "(hắn/y/nàng/gã/lão/ông/bà/ta/ngươi/huynh/đệ/tỷ/muội); "
                "tuyệt đối KHÔNG dùng tôi/anh ấy/cô ấy/cậu ta/ông ta/bà ta."
                if style_tone == "archaic"
                else "Dùng đại từ phù hợp ngữ cảnh và thể loại truyện."
            )
            payload_json = json.dumps([c.to_dict() for c in batch], ensure_ascii=False)
            prompt = (
                "Bạn là chuyên gia từ điển Hán–Việt cho tiểu thuyết mạng. "
                "Từ danh sách `candidates` dưới đây, hãy xác nhận mục nào là TÊN RIÊNG / THUẬT NGỮ MỚI "
                "(nhân vật, địa danh, tông môn, cảnh giới, pháp bảo, đan dược, công pháp, chức danh) "
                "và đặt bản dịch Hán-Việt chuẩn xác, thống nhất với `<existing_glossary>`. "
                "KHÔNG sửa term cũ đã có. TUYỆT ĐỐI không để sót chữ Hán/Nhật/Hàn trong `translation`. "
                f"{tone_note}\n"
                "Mục không phải tên riêng/thuật ngữ (từ thường, động từ, thành ngữ...) đưa vào `rejected`.\n"
                'Chỉ trả về JSON hợp lệ duy nhất: {"accepted": {"<term>": {"translation": "<Hán-Việt>", '
                '"category": "<character|location|sect|cultivation|item|other>", '
                '"narrator_pronoun": "<bắt buộc cho character hoặc null>"}}, '
                '"rejected": ["<term>", ...]}.\n\n'
                + (
                    f"<existing_glossary>\n{existing_excerpt}\n</existing_glossary>\n\n"
                    if existing_excerpt
                    else ""
                )
                + f"<candidates>\n{payload_json}\n</candidates>"
            )
            ro_settings = json.dumps(
                {
                    "useG1Credits": False,
                    "agentMode": "accept-edits",
                    "toolPermission": "request-review",
                    "allowNonWorkspaceAccess": False,
                    "permissions": {
                        "allow": [],
                        "deny": [
                            "command(*)",
                            "mcp(*)",
                            "read_url(*)",
                            "execute_url(*)",
                            "write_file(*)",
                        ],
                    },
                },
                separators=(",", ":"),
            )
            sess = self.agy_runner.open_translation_session(
                workspace=self.workspace_root,
                model=model,
                run_id=self.config.run_id,
                settings_json=ro_settings,
                timeout_seconds=min(300, self.config.translation_timeout_seconds),
                log_dir=self.run_dir / "harness",
            )
            try:
                res = sess.send_turn(
                    prompt,
                    timeout_seconds=min(300, self.config.translation_timeout_seconds),
                )
            finally:
                try:
                    sess.close()
                except Exception:
                    pass
            res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
            is_failed = (
                getattr(res, "timed_out", False)
                or getattr(res, "cancelled", False)
                or getattr(res, "exit_code", 0) not in (None, 0)
                or res_data.get("status") == "ERROR"
            )
            self._record_agy_invocation(
                "glossary_mining",
                res,
                model=model,
                status="failed" if is_failed else "ok",
            )
            if is_failed:
                return False
            raw_txt = str(
                res_data.get("response")
                or res_data.get("result")
                or res_data.get("text")
                or ""
            )
            parsed = _extract_json_object(raw_txt)
            if not isinstance(parsed, dict):
                return False
            accepted_raw = parsed.get("accepted")
            rejected_raw = parsed.get("rejected")
            if not isinstance(accepted_raw, dict) or not isinstance(rejected_raw, list):
                return False

            allowed_terms = {c.term for c in batch}
            new_terms: dict[str, GlossaryTerm] = {}
            for raw_k, raw_v in accepted_raw.items():
                term = str(raw_k or "").strip()
                if (
                    not term
                    or term not in allowed_terms
                    or term in glossary.terms
                    or not isinstance(raw_v, dict)
                ):
                    continue
                trans = str(raw_v.get("translation") or "").strip()
                if not trans or EAST_ASIAN_SCRIPT_RE.search(trans):
                    continue
                cat = str(raw_v.get("category") or "other").strip().lower()
                if cat not in {
                    "character",
                    "location",
                    "sect",
                    "cultivation",
                    "item",
                    "other",
                }:
                    cat = "other"
                narr = raw_v.get("narrator_pronoun")
                dial = raw_v.get("dialogue_pronouns")
                new_terms[term] = GlossaryTerm(
                    translation=trans,
                    category=cat,
                    source=f"chapter_{current_cid}_proposal",
                    is_canonical=False,
                    narrator_pronoun=str(narr).strip()
                    if isinstance(narr, str) and narr.strip()
                    else None,
                    dialogue_pronouns=str(dial).strip()
                    if isinstance(dial, str) and dial.strip()
                    else None,
                )

            new_terms = sanitize_archaic_pronoun_fields(new_terms, tone=style_tone)
            dedup_rej = list(
                dict.fromkeys(
                    str(x).strip()
                    for x in rejected_raw
                    if isinstance(x, str)
                    and str(x).strip() in allowed_terms
                    and str(x).strip() not in new_terms
                    and str(x).strip() not in glossary.terms
                )
            )
            if new_terms:
                merged, _ = prepare_glossary_merge(
                    self.workspace_root, current_cid, new_terms
                )
                atomic_write_yaml(self.paths.glossary, merged)
                clear_glossary_caches()
            if dedup_rej:
                append_rejected_candidates(self.workspace_root, dedup_rej)
            stats["terms_accepted"] = len(new_terms)
            stats["candidates_rejected"] = len(dedup_rej)
            record_mined_window(self.run_dir, window_ids[0], window_ids[-1], stats)
            gm = self.hs["glossary_windows_mined"]
            gm["windows"] += 1
            for key, value in stats.items():
                gm[key] = gm.get(key, 0) + value
            return True
        except Exception:
            logging.getLogger(__name__).warning(
                "Cloud-light easy glossary mining failed at chapter %s; falling back to local",
                current_cid,
                exc_info=True,
            )
            return False

    def _maybe_mine_local_window(
        self, catalog: ChapterCatalog, bstate: BookState, current_cid: int
    ) -> None:
        """Mine provisional glossary terms locally ONCE per window (0 cloud tokens, preserves KV-cache)."""
        if is_chapter_in_mined_window(self.run_dir, current_cid):
            return
        state_by_id = {c.chapter_id: c for c in bstate.chapters}
        window_ids: list[int] = []
        window_texts: list[str] = []
        for ch in catalog.chapters:
            if ch.chapter_id < current_cid:
                continue
            if (
                self.config.seed_chapters > 0
                and ch.chapter_id <= self.config.seed_chapters
            ):
                continue
            st = state_by_id.get(ch.chapter_id)
            if st and st.translation.status is StageStatus.COMPLETED:
                continue
            raw_p = self.paths.raw / ch.raw_filename
            if not raw_p.is_file():
                break
            try:
                raw_content = raw_p.read_text(encoding="utf-8")
            except OSError:
                break
            window_ids.append(ch.chapter_id)
            window_texts.append(raw_content)
            if len(window_ids) >= self.config.hybrid_glossary_window_chapters:
                break
        if not window_ids:
            return
        try:
            start_stop = self._ensure_llama_started()
            if start_stop is not None:
                return
            glossary = _load_glossary(self.paths)
            rejected = load_rejected_candidates(self.workspace_root)
            title_terms = self._excluded_book_title_terms()
            cjk_title = next(iter(title_terms), None)
            clean_window_texts = [
                _strip_leading_book_title_header(t, cjk_title) for t in window_texts
            ]
            cands = extract_window_glossary_candidates(
                clean_window_texts,
                existing_terms=set(glossary.terms.keys()) | title_terms,
                rejected_terms=rejected,
            )
            batch = cands[: self.config.hybrid_glossary_batch_candidates]
            stats = {
                "candidates_sent": len(batch),
                "terms_accepted": 0,
                "candidates_rejected": 0,
            }
            ran_any_subbatch = not batch
            if batch:
                all_terms: dict[str, Any] = {}
                all_rej: list[str] = []
                glossary_items = list(glossary.terms.items())

                def _excerpt_for_subbatch(sub: list[Any]) -> str:
                    cjk_chars = {
                        ch
                        for cand in sub
                        for ch in str(getattr(cand, "term", "") or "")
                        if "\u4e00" <= ch <= "\u9fff"
                    }
                    matched = [
                        (k, v)
                        for k, v in glossary_items
                        if any(ch in k for ch in cjk_chars)
                    ]
                    selected = matched[-20:] if matched else glossary_items[-10:]
                    return "\n".join(f"{k} => {v.translation}" for k, v in selected)

                def _mine_subbatch(sub: list[Any], *, allow_split: bool = True) -> None:
                    nonlocal ran_any_subbatch
                    try:
                        sub_terms, sub_rej, res = (
                            self.llama_runner.extract_glossary_local(
                                chapter_id=current_cid,
                                candidates=[c.to_dict() for c in sub],
                                existing_glossary_text=_excerpt_for_subbatch(sub),
                                max_tokens=LOCAL_GLOSSARY_MAX_TOKENS,
                                balanced=True,
                            )
                        )
                        ran_any_subbatch = True
                        self._record_local_invocation(
                            chapter_id=current_cid, subphase="local_glossary", res=res
                        )
                        if is_cut(res) and allow_split and len(sub) > 10:
                            mid = len(sub) // 2
                            _mine_subbatch(sub[:mid], allow_split=False)
                            _mine_subbatch(sub[mid:], allow_split=False)
                            return
                        all_terms.update(sub_terms)
                        all_rej.extend(sub_rej)
                    except LlamaContextOverflowError:
                        if allow_split and len(sub) > 10:
                            mid = len(sub) // 2
                            _mine_subbatch(sub[:mid], allow_split=False)
                            _mine_subbatch(sub[mid:], allow_split=False)
                            return
                        self.hs["glossary_windows_mined"]["warnings"] += 1
                    except Exception:
                        self.hs["glossary_windows_mined"]["warnings"] += 1

                for start_i in range(0, len(batch), LOCAL_GLOSSARY_SUBBATCH_MAX):
                    _mine_subbatch(
                        batch[start_i : start_i + LOCAL_GLOSSARY_SUBBATCH_MAX]
                    )

                style_tone = str(self._load_style_data().get("tone") or "")
                all_terms = sanitize_archaic_pronoun_fields(all_terms, tone=style_tone)
                new_only = {
                    k: v for k, v in all_terms.items() if k not in glossary.terms
                }
                if new_only:
                    merged, _ = prepare_glossary_merge(
                        self.workspace_root, current_cid, new_only
                    )
                    atomic_write_yaml(self.paths.glossary, merged)
                    clear_glossary_caches()
                dedup_rej = list(dict.fromkeys(all_rej))
                if dedup_rej:
                    append_rejected_candidates(self.workspace_root, dedup_rej)
                stats["terms_accepted"] = len(new_only)
                stats["candidates_rejected"] = len(dedup_rej)
            if ran_any_subbatch:
                record_mined_window(self.run_dir, window_ids[0], window_ids[-1], stats)
                gm = self.hs["glossary_windows_mined"]
                gm["windows"] += 1
                for key, value in stats.items():
                    gm[key] = gm.get(key, 0) + value
        except Exception:
            self.hs["glossary_windows_mined"]["warnings"] += 1

    def _plan_easy_spans(
        self,
        *,
        cid: int,
        raw_text: str,
        prompt_ctx: dict[str, Any],
        slot: int,
    ) -> list[dict[str, Any]]:
        return plan_easy(raw_text, cid, prompt_ctx, slot)

    def _render_easy_continuation(
        self,
        *,
        chunk_raw: str,
        cid: int,
        prompt_ctx: dict[str, Any],
        prev_chunk_vi: str,
        slot: int,
        span_plan: dict[str, Any],
    ) -> dict[str, Any]:
        return render_easy_span(
            raw_span=chunk_raw,
            chapter=cid,
            context=prompt_ctx,
            continuation=True,
            continuation_tail=prev_chunk_vi,
            slot=slot,
        )

    def _generate_easy_span(
        self,
        *,
        cid: int,
        active_plan: dict[str, Any],
        chunk_raw: str,
        is_cont: bool,
        is_note: bool,
        style_data: dict[str, Any],
        ctx_chunk: GlossaryContext,
        prev_tail: str,
    ) -> tuple[Any, dict[str, Any] | None]:
        return self._call_local_with_crash_breaker(
            lambda msgs=active_plan["messages"], mt=active_plan["max_tokens"]: (
                self.llama_runner._chat_complete(  # noqa: SLF001
                    msgs,
                    max_tokens=min(12288, max(512, int(mt))),
                    temperature=EASY_SAMPLING["temperature"],
                    top_p=EASY_SAMPLING["top_p"],
                    top_k=EASY_SAMPLING["top_k"],
                    min_p=EASY_SAMPLING["min_p"],
                    cache_prompt=True,
                    logit_bias=self.llama_runner._ensure_cjk_logit_bias(),  # noqa: SLF001
                )
            )
        )

    def _retry_easy_note(
        self,
        *,
        cid: int,
        chunk_raw: str,
        note_guidance: str,
        style_data: dict[str, Any],
        ctx_chunk: GlossaryContext,
    ) -> tuple[Any, dict[str, Any] | None]:
        retry_prompt_raw = (
            f"{chunk_raw}\n\n"
            f"[YÊU CẦU SỬA LỖI BẮT BUỘC — KHÔNG DỊCH DÒNG NÀY]: {note_guidance}"
        )
        return self._call_local_with_crash_breaker(
            lambda rt=retry_prompt_raw: self.llama_runner.translate_text(
                chapter_id=cid,
                style_data=style_data,
                glossary_context_text=_format_local_glossary_compact(ctx_chunk),
                prev_tail_text="",
                raw_text=rt,
            )
        )

    def _on_easy_span_draft(
        self,
        *,
        cid: int,
        span_idx: int,
        span: tuple[int, int],
        text: str,
        prev_span_repaired: bool,
    ) -> None:
        return None

    def _on_easy_span_repaired(
        self,
        *,
        cid: int,
        span_idx: int,
        span: tuple[int, int],
        text: str,
        kind: str,
        applied: bool,
    ) -> None:
        return None

    def _on_easy_chapter_promoted(
        self,
        *,
        cid: int,
        text: str,
        prom_hash: str,
        is_note: bool,
    ) -> None:
        return None

    def _easy_ranges(
        self,
        *,
        cid: int,
        raw_text: str,
        chapter_ctx: GlossaryContext,
        prev_tail_chapter: str,
        style_data: dict[str, Any],
        style_tone: str,
        is_note: bool = False,
        prev_is_note: bool = False,
    ) -> tuple[list[str], int, list[dict[str, str]], bool, dict[str, Any] | None]:
        """Execute unified easy-v1 local translation + CPU deterministic checks + 1 local JSON repair."""
        import re as _re

        cont_leak_re = _re.compile(
            r"^\s*(?:#*\s*)?(?:Chương|Chuong)\s+\d+\s*[—–\-:]?\s*PHẦN TIẾP NỐI[^\n]*\r?\n*",
            _re.IGNORECASE,
        )
        slot = self._slot_context()
        gloss_dict = {
            src: entry.model_dump(mode="json")
            for src, entry in (chapter_ctx.terms or {}).items()
        }
        overrides: dict[str, Any] = {
            "hybrid_max_local_cjk": self.config.hybrid_max_local_cjk,
            "hybrid_chunk_threshold_explicit": self.config.hybrid_chunk_threshold_explicit,
            "hybrid_chunk_threshold_cjk": self.config.hybrid_chunk_threshold_cjk,
            "hybrid_chunk_target_explicit": self.config.hybrid_chunk_target_explicit,
            "hybrid_chunk_target_cjk": self.config.hybrid_chunk_target_cjk,
        }
        prompt_ctx: dict[str, Any] = {
            "style": style_data,
            "tail": prev_tail_chapter,
            "glossary": gloss_dict,
            "note": bool(is_note),
            "prev_is_note": bool(prev_is_note),
            "observed_slot": slot,
            "overrides": overrides,
        }
        plans = self._plan_easy_spans(
            cid=cid,
            raw_text=raw_text,
            prompt_ctx=prompt_ctx,
            slot=slot,
        )
        if any(p["route"] == "agy" for p in plans):
            return [], 0, [], True, None

        translated_chunks: list[str] = []
        ch_repaired = 0
        ch_warnings: list[dict[str, str]] = []
        is_chunked = len(plans) > 1
        prev_chunk_vi = ""
        prev_span_repaired = False

        for idx, span_plan in enumerate(plans):
            self.hs["local_chunks"]["total"] += 1
            s_start, s_end = span_plan["span"]
            chunk_raw = raw_text[s_start:s_end]
            is_cont = idx > 0
            active_plan = span_plan
            if is_cont:
                active_plan = self._render_easy_continuation(
                    chunk_raw=chunk_raw,
                    cid=cid,
                    prompt_ctx=prompt_ctx,
                    prev_chunk_vi=prev_chunk_vi,
                    slot=slot,
                    span_plan=span_plan,
                )
                if active_plan["route"] != "local":
                    return [], ch_repaired, ch_warnings, True, None

            ctx_chunk = build_chapter_glossary_context(
                self.workspace_root, cid, chunk_raw
            )
            res, stop = self._generate_easy_span(
                cid=cid,
                active_plan=active_plan,
                chunk_raw=chunk_raw,
                is_cont=is_cont,
                is_note=is_note,
                style_data=style_data,
                ctx_chunk=ctx_chunk,
                prev_tail=prev_chunk_vi if is_cont else prev_tail_chapter,
            )
            if stop is not None:
                return [], ch_repaired, ch_warnings, False, stop
            self._record_local_invocation(
                chapter_id=cid,
                subphase="chunk" if is_chunked else "translate",
                res=res,
            )
            raw_piece = (
                cont_leak_re.sub("", res.content or "") if is_cont else res.content
            )
            text = self._postprocess_chunk_text(
                raw_piece,
                chapter_id=cid,
                is_continuation=is_cont,
                ctx=ctx_chunk,
                raw_text=chunk_raw,
            )
            self._on_easy_span_draft(
                cid=cid,
                span_idx=idx,
                span=(int(s_start), int(s_end)),
                text=text,
                prev_span_repaired=prev_span_repaired,
            )
            ver = verify_chunk_translation(
                chunk_raw,
                text,
                ctx_chunk,
                is_continuation=is_cont,
                style_tone=style_tone,
                chapter_id=None if is_cont else cid,
            )
            bad_lines = list(ver.bad_lines)
            if not is_cont:
                raw_first = next(
                    (ln.strip() for ln in chunk_raw.splitlines() if ln.strip()), ""
                )
                vi_lines = text.splitlines()
                vi_first = vi_lines[0].strip() if vi_lines else ""
                if (
                    raw_first
                    and len(raw_first) <= 60
                    and not is_scene_divider_line(raw_first)
                    and _re.fullmatch(
                        rf"#\s*(?:Chương|Chuong)\s+{cid}\s*:?\s*",
                        vi_first,
                        flags=_re.IGNORECASE,
                    )
                    and not any(b.get("line") == 1 for b in bad_lines)
                ):
                    bad_lines.insert(
                        0,
                        {
                            "line": 1,
                            "reason": (
                                f"missing_chapter_subtitle: dòng 1 đang thiếu tiêu đề sau dấu hai chấm; "
                                f"phải dịch tiêu đề gốc '{raw_first}' thành '# Chương {cid}: <Tiêu đề tiếng Việt>'"
                            ),
                            "text": vi_first,
                        },
                    )
            bracket_bad = (
                [] if is_note else find_bracket_fidelity_bad_lines(chunk_raw, text)
            )
            if bracket_bad:
                existing_bad_lines = {int(b.get("line", -1)) for b in bad_lines}
                for bk_bad in bracket_bad:
                    if bk_bad["line"] not in existing_bad_lines:
                        bad_lines.append(bk_bad)
                        existing_bad_lines.add(bk_bad["line"])
            has_bad = 0 < len(bad_lines) <= MAX_SURGICAL_BAD_LINES
            if (
                (not ver.ok or len(bad_lines) > len(ver.bad_lines))
                and ver.length_ratio_ok
                and has_bad
            ):
                self.hs["local_surgical_repairs"]["attempted"] += 1
                rep_out, stop = self._call_local_with_crash_breaker(
                    lambda bl=bad_lines, cc=_format_local_glossary_compact(ctx_chunk), tl=text.splitlines(), rt=chunk_raw: (
                        self.llama_runner.repair_lines(
                            chapter_id=cid,
                            bad_lines=bl,
                            glossary_context_text=cc,
                            style_data=style_data,
                            translated_lines=tl,
                            raw_text=rt,
                            balanced=False,
                        )
                    )
                )
                if stop is not None:
                    return [], ch_repaired, ch_warnings, False, stop
                patches, rep_res = rep_out
                self._record_local_invocation(
                    chapter_id=cid, subphase="local_repair", res=rep_res
                )
                span_was_repaired = False
                if patches:
                    candidate_text = _apply_line_patches(text, patches)
                    candidate_text = self._postprocess_chunk_text(
                        candidate_text,
                        chapter_id=cid,
                        is_continuation=is_cont,
                        ctx=ctx_chunk,
                        raw_text=chunk_raw,
                    )
                    text = candidate_text
                    ver = verify_chunk_translation(
                        chunk_raw,
                        text,
                        ctx_chunk,
                        is_continuation=is_cont,
                        style_tone=style_tone,
                        chapter_id=None if is_cont else cid,
                    )
                    bracket_ok_after = (
                        True
                        if is_note
                        else not find_bracket_fidelity_bad_lines(chunk_raw, text)
                    )
                    span_was_repaired = True
                    if (
                        ver.ok or _is_adherence_acceptable(ver, after_repair=True)
                    ) and bracket_ok_after:
                        self.hs["local_surgical_repairs"]["succeeded"] += 1
                        self.hs["local_chunks"]["repaired"] += 1
                        ch_repaired += 1
                self._on_easy_span_repaired(
                    cid=cid,
                    span_idx=idx,
                    span=(int(s_start), int(s_end)),
                    text=text,
                    kind="json_patch",
                    applied=span_was_repaired,
                )
                prev_span_repaired = prev_span_repaired or span_was_repaired

            if is_note and not is_chunked:
                note_errs, note_guidance = describe_author_note_fidelity_issues(
                    chunk_raw, text, chapter_id=cid
                )
                if note_errs:
                    self.hs["local_surgical_repairs"]["attempted"] += 1
                    rep_note_out, stop = self._retry_easy_note(
                        cid=cid,
                        chunk_raw=chunk_raw,
                        note_guidance=note_guidance,
                        style_data=style_data,
                        ctx_chunk=ctx_chunk,
                    )
                    if stop is not None:
                        return [], ch_repaired, ch_warnings, False, stop
                    self._record_local_invocation(
                        chapter_id=cid, subphase="local_repair", res=rep_note_out
                    )
                    cand_text = self._postprocess_chunk_text(
                        rep_note_out.content,
                        chapter_id=cid,
                        is_continuation=False,
                        ctx=ctx_chunk,
                        raw_text=chunk_raw,
                    )
                    cand_errs, _ = describe_author_note_fidelity_issues(
                        chunk_raw, cand_text, chapter_id=cid
                    )
                    cand_ver = verify_chunk_translation(
                        chunk_raw,
                        cand_text,
                        ctx_chunk,
                        is_continuation=False,
                        style_tone=style_tone,
                        chapter_id=cid,
                    )
                    if (
                        not cand_errs
                        and cand_ver.length_ratio_ok
                        and cand_ver.cjk_char_count == 0
                        and "YÊU CẦU SỬA LỖI BẮT BUỘC" not in cand_text
                    ):
                        text = cand_text
                        ver = cand_ver
                        self.hs["local_surgical_repairs"]["succeeded"] += 1
                        self.hs["local_chunks"]["repaired"] += 1
                        ch_repaired += 1
                    else:
                        logging.getLogger(__name__).warning(
                            "Author note fidelity check failed for chapter %s after local retry; escalating: %s",
                            cid,
                            cand_errs or note_errs,
                        )
                        return [], ch_repaired, ch_warnings, True, None
            if not is_note and has_severe_bracket_collapse(chunk_raw, text):
                logging.getLogger(__name__).warning(
                    "Severe bracket collapse after local repair for chapter %s; escalating",
                    cid,
                )
                return [], ch_repaired, ch_warnings, True, None
            if not ver.length_ratio_ok or ver.cjk_char_count > 0:
                return [], ch_repaired, ch_warnings, True, None
            text, replaced = replace_residual_multiword_rejected_aliases(
                text, ctx_chunk
            )
            if replaced > 0:
                self.hs["residual_alias_replacements"] += replaced
            if ver.missing_terms:
                ch_warnings.extend(ver.missing_terms)
            translated_chunks.append(text.strip())
            prev_chunk_vi = text

        return translated_chunks, ch_repaired, ch_warnings, False, None

    def _tag_invocation(self, inv: dict, res: Any):
        if not self.balanced or not self._state:
            return
        inv.update(id=str(uuid4()), attempt_id=self._attempt_id, range=self._span())
        if self._part:
            inv.update(
                order=list(self._part.order),
                boundary_reason=self._part.reason,
                scene_class=self._part.scene_class,
                source_span=self._span(),
                agy_tail=self._state.escalated > 0,
                chunk_index=len(self._state.accepted),
            )
        if inv["backend"] == "llama_server":
            if inv.get("subphase") in ("translate", "chunk"):
                inv.update(self._prompt_meta)
            inv["slot_context"] = self.hs.get("slot_context")
            for key in ("finish_reason", "requested_max_tokens", "truncated"):
                inv[key] = getattr(res, key, None)

    def _span(self):
        return (
            [self._part.start, self._part.end]
            if self._part
            else [0, len(self._state.raw)]
        )

    def _event(
        self, route, step, decision=None, *, before=None, inv=None, action=None, **flags
    ):
        row = dict(
            revision=self.config.hybrid_quality_revision,
            chapter_id=self._state.cid,
            attempt=self._attempt,
            attempt_id=self._attempt_id,
            range=self._span(),
            route=route,
            step=step,
            action=action or (decision.action if decision else "reject"),
            **flags,
        )
        if inv:
            row.update(
                invocation_id=inv["id"],
                wall_seconds=inv.get("duration_seconds"),
                finish_reason=inv.get("finish_reason") or flags.get("finish_reason"),
                requested_max_tokens=inv.get("requested_max_tokens"),
            )
            row.update(
                {
                    k: v
                    for k, v in inv.get("usage", {}).items()
                    if k
                    in {
                        "input_tokens",
                        "output_tokens",
                        "cache_read_tokens",
                        "total_tokens",
                        "thinking_tokens",
                    }
                }
            )
        if before:
            row.update(decision_before=before.status, codes_before=before.codes)
        if decision:
            row.update(decision_after=decision.status, codes_after=decision.codes)
        self.tracer.record_quality(row)

    def _collision(self, decision, text):
        if decision.action != "block":
            return
        state = self._state
        stem = f"collision-{state.cid}-{self._attempt_id}"
        atomic_write_text(self.run_dir / "staging" / (stem + ".txt"), text)
        atomic_write_text(
            self.run_dir / (stem + ".yaml"),
            yaml.safe_dump(
                dict(
                    source_sha256=sha256(state.raw.encode()).hexdigest(),
                    chapter_id=state.cid,
                    range=self._span(),
                    snapshot_sha256=sha256(
                        state.ctx.model_dump_json().encode()
                    ).hexdigest(),
                    collisions=[
                        dict(**f.evidence, line=f.target_line)
                        for f in decision.findings
                        if f.action == "block"
                    ],
                ),
                allow_unicode=True,
            ),
        )
        raise _Collision(decision.reason)

    def _check_previous_collision(self, state):
        for path in self.run_dir.glob(f"collision-{state.cid}-*.yaml"):
            prior = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not isinstance(prior, dict):
                raise ValueError("invalid collision report")
            if (
                prior.get("snapshot_sha256")
                == sha256(state.ctx.model_dump_json().encode()).hexdigest()
                and prior.get("source_sha256") == sha256(state.raw.encode()).hexdigest()
            ):
                raise _Collision("glossary_alias_collision")

    def _prepare_quality_record(
        self, chapter_id: int, raw: str, text: str
    ) -> QualityRecord | None:
        if not self.balanced:
            return None
        state = self._state
        canonical = canonical_chapter_text(text, chapter_id)
        decision = assess(
            raw,
            canonical,
            state.ctx,
            chapter_ctx=state.ctx,
            tone=state.tone,
            scope="chapter",
            repaired=True,
        )
        self._event("deterministic", "assemble", decision)
        self._collision(decision, canonical)
        if decision.status == "FAIL":
            raise _Rejected(decision)
        counts = Counter()
        for finding in decision.findings:
            line = finding.evidence.get("source_line")
            if not line and finding.source_spans:
                line = raw.count("\n", 0, finding.source_spans[0][0]) + 1
            counts[(finding.code, finding.target_line, line)] += 1
        return QualityRecord(
            chapter_id=chapter_id,
            sha256=sha256(canonical.encode()).hexdigest(),
            revision=self.config.hybrid_quality_revision,
            findings=[
                dict(code=code, target_line=target, source_line=source, count=count)
                for (code, target, source), count in counts.items()
            ],
        )

    def _slot_context(self):
        if self._slot is None:
            configured = getattr(self.llama_runner, "ctx_size", 16384)
            probe = getattr(self.llama_runner, "observed_slot_context", None)
            observed = probe() if probe else None
            self._slot = min(configured, observed) if observed else configured
            self.hs["slot_context"] = dict(
                configured=configured,
                observed=observed,
                effective=self._slot,
                source="props" if observed and observed <= configured else "configured",
            )
        return self._slot

    def _failed_local_call(self, step, reason):
        repair = step in ("repair", "post_agy_repair")
        inv = self._record_local_invocation(
            chapter_id=self._state.cid,
            subphase="post_agy_repair"
            if step == "post_agy_repair"
            else "local_repair"
            if repair
            else "chunk",
            res=None,
            status="failed",
            failure_reason=reason,
        )
        self._event(
            "local",
            "repair" if repair else step,
            inv=inv,
            finish_reason=reason,
            attempted=repair,
            action="reject"
            if repair
            else "resplit"
            if reason == "overflow"
            else "retry",
        )

    def _run_balanced_chunk(
        self, part: ChunkPlan, state: BalancedChapter, *, local_only=False
    ) -> ChunkOutcome:
        self._part = part
        raw = state.raw[part.start : part.end]
        ctx = GlossaryContext(
            chapter_id=state.cid,
            terms={k: v for k, v in state.ctx.terms.items() if k in raw},
        )
        compact = _format_local_glossary_compact(ctx)
        self._prompt_meta = {}
        if self._benchmark_prompt is not None:
            messages, planned = self._benchmark_prompt(state, part, raw, compact)
        else:
            terms = select_glossary(raw, ctx)
            if terms.overflow:
                children = split_for_budget(state.raw, part)
                if children:
                    self._event("deterministic", "split", action="resplit")
                    return ChunkOutcome("split", children=children)
            messages, planned = plan_prompt(
                slot=state.slot,
                cjk=part.cjk_count,
                chapter=state.cid,
                continuation=part.continuation,
                style=state.style,
                tail=state.tail,
                raw=raw,
                terms=terms,
            )
            self._prompt_meta = dict(
                required_glossary_overflow=terms.overflow,
                effective_style_digest=sha256(
                    messages[0]["content"].encode()
                ).hexdigest(),
            )
        repairs = 0
        repaired = False

        def check(text, **kwargs):
            return assess(
                raw,
                text,
                ctx,
                chapter_ctx=state.ctx,
                tone=state.tone,
                scope="continuation" if part.continuation else "first",
                **kwargs,
            )

        def normalize(text, model_step=None):
            # Protect names even before orthography and duplicate-heading edits.
            if alias_collisions(state.ctx, text):
                decision = check(text)
                self._event(
                    ("local" if model_step == "repair" else route)
                    if model_step
                    else "deterministic",
                    model_step or "assess",
                    decision,
                    inv=inv if model_step else None,
                    attempted=model_step == "repair",
                )
                self._collision(decision, text)
            clean = (
                strip_duplicate_continuation_header(text)
                if part.continuation
                else normalize_hybrid_chunk0_header(text, state.cid)
            )
            clean = normalize_scene_dividers(raw, clean)
            clean = normalize_chunk_quotes(
                "\n".join(
                    normalize_cjk_punctuation(line) for line in clean.splitlines()
                )
            )
            if not (
                alias_collisions(state.ctx, clean)
                or review_alias_collisions(state.ctx, clean)
            ):
                clean = canonicalize_glossary_orthography(clean, state.ctx)
            return clean

        for route in ("local",) if local_only else ("local", "agy_chunk"):
            inv = {}
            cut = False
            if route == "local":
                result = None
                if planned.fits:
                    try:
                        result, stop = self._call_local_with_crash_breaker(
                            lambda: self.llama_runner.translate_balanced(
                                messages=messages,
                                cjk=part.cjk_count,
                                chars=len(raw),
                                slot_ctx=state.slot,
                                max_tokens=planned.max_tokens,
                            ),
                            balanced_step="translate",
                        )
                    except LlamaContextOverflowError as exc:
                        stop = None
                        if exc.sent:
                            self._failed_local_call("translate", "overflow")
                    if stop:
                        return ChunkOutcome("stop", stop=stop)
                if result is None:
                    children = split_for_budget(state.raw, part)
                    if children:
                        self._event("deterministic", "split", action="resplit")
                        return ChunkOutcome("split", children=children)
                    continue
                inv = self._record_local_invocation(
                    chapter_id=state.cid,
                    subphase="chunk"
                    if part.parent_id or part.start or part.end < len(state.raw)
                    else "translate",
                    res=result,
                )
                if self.observer and not part.continuation:
                    self.observer("rendered_tail", self, messages=messages)
                cut = is_cut(result)
                candidate = result.content
            else:
                candidate, stop = self._escalate_chunk_to_agy(
                    chapter_id=state.cid,
                    chunk_idx=len(state.accepted),
                    raw_chunk=raw,
                    glossary_yaml=_format_glossary_yaml(ctx),
                    prev_tail_text=state.tail,
                    is_continuation=part.continuation,
                    style_data=state.style,
                    invocation=inv,
                )
                if inv:
                    self.hs["local_chunks"]["escalated_to_agy"] += 1
                    self._event(
                        "deterministic", "escalate", action="escalate", escalated=True
                    )
                if not candidate:
                    if inv:
                        self._event(route, "translate", inv=inv)
                    return ChunkOutcome("fallback", stop=stop)
            text = normalized = normalize(candidate, "translate")
            decision = check(text, cut=cut)
            self._event(route, "translate", decision, inv=inv)
            self._collision(decision, text)
            if decision.action == "resplit":
                children = (
                    split_for_retry(state.raw, part) if route == "local" else None
                )
                if children:
                    self._event("deterministic", "split", decision, action="resplit")
                    return ChunkOutcome("split", children=children)
                continue
            if (
                "rejected_alias" in decision.codes
                and "folded_alias_collision" not in decision.codes
            ):
                edited, count = replace_residual_multiword_rejected_aliases(
                    text, state.ctx
                )
                if count:
                    edited = normalize(edited)
                    after = check(edited)
                    self._event("deterministic", "alias", after, before=decision)
                    self._collision(after, edited)
                    if accept_edit(decision, after, {"rejected_alias"}):
                        text, decision = edited, after
                        self.hs["residual_alias_replacements"] += count
            bad = repair_targets(decision, text.splitlines())
            if bad and repairs < self.config.max_repair_attempts:
                repairs += 1
                repair_step = "repair" if route == "local" else "post_agy_repair"
                try:
                    repair, stop = self._call_local_with_crash_breaker(
                        lambda: self.llama_runner.repair_lines(
                            chapter_id=state.cid,
                            bad_lines=bad,
                            glossary_context_text=compact,
                            style_data=state.style,
                            translated_lines=text.splitlines(),
                            raw_text=raw,
                            balanced=True,
                            slot_ctx=state.slot,
                        ),
                        balanced_step=repair_step,
                    )
                except LlamaContextOverflowError as exc:
                    if exc.sent:
                        self._failed_local_call(repair_step, "overflow")
                    else:
                        repairs -= 1
                    repair, stop = None, None
                if stop:
                    return ChunkOutcome("stop", stop=stop)
                if repair:
                    patches, res = repair
                    inv = self._record_local_invocation(
                        chapter_id=state.cid,
                        subphase="local_repair"
                        if route == "local"
                        else "post_agy_repair",
                        res=res,
                    )
                    targets = {
                        f.code for f in decision.findings if f.action == "repair"
                    }
                    before = decision
                    applied = False
                    if validate_patches(
                        json.dumps(dict(patches=patches)),
                        {b["line"] for b in bad},
                        cut=is_cut(res),
                    ):
                        edited = normalize(_apply_line_patches(text, patches), "repair")
                        after = check(edited)
                        if after.action == "block":
                            self._event(
                                "local",
                                "repair",
                                after,
                                before=before,
                                inv=inv,
                                attempted=True,
                            )
                            self._collision(after, edited)
                        if accept_edit(decision, after, targets):
                            applied = True
                            text, decision = edited, after
                    decision = check(text, repaired=True)
                    resolved = (
                        applied
                        and not targets.intersection(decision.codes)
                        and decision.status != "FAIL"
                    )
                    self._event(
                        "local",
                        "repair",
                        decision,
                        before=before,
                        inv=inv,
                        attempted=True,
                        patch_applied=applied,
                        resolved=resolved,
                        action="accept" if applied else "rollback",
                    )
                    repaired |= resolved
            if "modern_pronoun" in decision.codes and decision.status != "FAIL":
                decision = check(text, repaired=True)
                self._event("deterministic", "assess", decision)
            if decision.status != "FAIL":
                state.escalated += int(route == "agy_chunk")
                state.repaired += int(repaired)
                self.hs["local_chunks"]["repaired"] += int(repaired)
                return ChunkOutcome("accept", text, decision, normalized=normalized)
        return ChunkOutcome("fallback")

    def _balanced_ranges(self, state, chunks, *, local_only=False):
        if not local_only:  # Isolated replay already verified its frozen slot.
            state.slot = self._slot_context()
        if self.observer and not local_only and self._benchmark_prompt is None:
            self.observer("balanced_inputs", self, state=state)
        plans = (
            _initial_ranges(state, chunks)
            if self._benchmark_prompt is not None
            else plan_chapter(state.raw, state.ctx, self.config, tone=state.tone)
        )
        pending = deque(plans)
        while pending:
            part = pending.popleft()
            result = (
                self._run_balanced_chunk(part, state, local_only=True)
                if local_only
                else self._run_balanced_chunk(part, state)
            )
            if result.stop:
                if not local_only and _is_pause_stop(result.stop):
                    self._release_attempt(state.cid)
                return result.stop
            if result.children:
                pending.extendleft(reversed(result.children))
                rebuild_source(state.raw, [*state.accepted, *pending])
                continue
            self.hs["local_chunks"]["total"] += 1
            if result.action != "accept":
                self._part = None
                return None
            state.accepted.append(part)
            text = result.text.strip()
            suffix = ""
            if marker := part.boundary_after:
                suffix = "\n\n" + state.raw[marker.start : marker.end].strip()
                text += suffix
            if self.observer and not state.escalated:
                state.normalized.append(result.normalized.strip() + suffix)
            state.texts.append(text)
            state.tail = accepted_tail(text, chapter_boundary=False)
        self._part = None
        rebuild_source(state.raw, state.accepted)
        state.complete = True
        return None

    def _local_chunk(
        self,
        cid: int,
        chunk_raw: str,
        ctx: Any,
        ctx_compact: str,
        chapter_ctx_compact: str,
        prev_chunk_tail: str,
        is_cont: bool,
        is_chunked: bool,
        style_data: dict[str, Any],
        style_tone: str,
    ) -> tuple[str, Any, bool, dict[str, Any] | None]:
        """Run only the local translation and repair steps, without promotion."""
        res, stop = self._call_local_with_crash_breaker(
            lambda c=chunk_raw, cc=ctx_compact, scc=chapter_ctx_compact, pt=prev_chunk_tail, ic=is_cont: (
                self.llama_runner.translate_text(
                    chapter_id=cid,
                    style_data=style_data,
                    glossary_context_text=cc,
                    system_glossary_context_text=scc,
                    prev_tail_text=pt,
                    raw_text=c,
                    is_continuation=ic,
                )
            )
        )
        if stop is not None:
            return "", None, False, stop
        self._record_local_invocation(
            chapter_id=cid,
            subphase="chunk" if is_chunked else "translate",
            res=res,
        )
        text = self._postprocess_chunk_text(
            res.content,
            chapter_id=cid,
            is_continuation=is_cont,
            ctx=ctx,
            raw_text=chunk_raw,
        )
        if self.observer:
            if not is_cont:
                self.observer(
                    "local_tail", self, tail=legacy_prompt_tail(prev_chunk_tail)
                )
            self.observer("normalized", self, text=text)
        ver = verify_chunk_translation(
            chunk_raw,
            text,
            ctx,
            is_continuation=is_cont,
            style_tone=style_tone,
            chapter_id=None if is_cont else cid,
        )

        has_bad_lines = 0 < len(ver.bad_lines) <= MAX_SURGICAL_BAD_LINES
        only_missing_terms = (
            len(ver.bad_lines) == 0
            and 0 < len(ver.missing_terms) <= MAX_SURGICAL_BAD_LINES
        )
        repaired = False
        repaired_attempted = False
        if not ver.ok and ver.length_ratio_ok and (has_bad_lines or only_missing_terms):
            repaired_attempted = True
            self.hs["local_surgical_repairs"]["attempted"] += 1
            repair_result, stop = self._call_local_with_crash_breaker(
                lambda bl=ver.bad_lines, cc=ctx_compact, mt=ver.missing_terms, tl=text.splitlines(), rt=chunk_raw: (
                    self.llama_runner.repair_lines(
                        chapter_id=cid,
                        bad_lines=bl,
                        glossary_context_text=cc,
                        style_data=style_data,
                        missing_terms=mt or None,
                        translated_lines=tl,
                        raw_text=rt,
                    )
                )
            )
            if stop is not None:
                return "", None, False, stop
            patches, rep_res = repair_result
            self._record_local_invocation(
                chapter_id=cid, subphase="local_repair", res=rep_res
            )
            if patches:
                text = _apply_line_patches(text, patches)
            text = self._postprocess_chunk_text(
                text,
                chapter_id=cid,
                is_continuation=is_cont,
                ctx=ctx,
                raw_text=chunk_raw,
            )
            ver = verify_chunk_translation(
                chunk_raw,
                text,
                ctx,
                is_continuation=is_cont,
                style_tone=style_tone,
                chapter_id=None if is_cont else cid,
            )
            if ver.ok or _is_adherence_acceptable(ver, after_repair=True):
                self.hs["local_surgical_repairs"]["succeeded"] += 1
                self.hs["local_chunks"]["repaired"] += 1
                repaired = True

        skip_repair_quote_only = (
            not repaired_attempted
            and len(ver.bad_lines) > MAX_SURGICAL_BAD_LINES
            and _is_adherence_acceptable(ver, after_repair=True)
        )
        accepted = _is_adherence_acceptable(
            ver, after_repair=repaired_attempted or skip_repair_quote_only
        )
        if self.observer:
            self.observer("processed", self, text=text, accepted=accepted)
        return text, ver if accepted else None, repaired, None

    def run_translation_loop(self) -> dict[str, Any]:
        try:
            return self._translation_loop()
        except (OSError, ValueError, yaml.YAMLError) as exc:
            if not self.balanced:
                raise
            return _blocked(str(exc))

    def _translation_loop(self) -> dict[str, Any]:
        project_root = find_project_root(self.workspace_root)
        try:
            snapshot_interval = TranslationSettings(
                _env_file=project_root / ".env"
            ).glossary_snapshot_interval
        except Exception:
            snapshot_interval = 50
        style_data = self._load_style_data()
        style_tone = str(style_data.get("tone") or "")

        r_store = None
        sc_dig = ""
        easy_official_count = 0
        easy_streak = 0
        easy_epoch = 0
        easy_first_fail: int | None = None
        easy_conf_pending: dict[str, Any] | None = None
        easy_locked_to_agy = False
        drained_streaming_qa = False
        if self.easy:
            from dich_truyen_agent.orchestrator.routing_store import RoutingStore

            r_store = RoutingStore(self.run_dir)
            sc_dig = (
                sha256(self.paths.source_scope.read_bytes()).hexdigest()
                if self.paths.source_scope.is_file()
                else (
                    sha256(self.paths.chapters.read_bytes()).hexdigest()
                    if self.paths.chapters.is_file()
                    else ""
                )
            )
            loaded_r = r_store.load(sc_dig) if sc_dig else {}
            easy_official_count = int(loaded_r.get("audit_count", 0))
            easy_streak = int(loaded_r.get("streak", 0))
            easy_epoch = int(loaded_r.get("epoch", 0))
            easy_first_fail = (loaded_r.get("state") or {}).get("first_fail_chapter")
            easy_conf_pending = loaded_r.get("confirmation_pending")
            easy_locked_to_agy = loaded_r.get("locked_engine") == "agy"

        try:
            while True:
                catalog = load_yaml_model(self.paths.chapters, ChapterCatalog)
                for ch in catalog.chapters:
                    if (
                        self.paths.reports / f"promotion-journal-{ch.chapter_id}.yaml"
                    ).is_file():
                        rec = recover_chapter_promotion(
                            self.workspace_root, ch.chapter_id
                        )
                        if rec.status is not OperationStatus.OK:
                            return {
                                "status": "blocked",
                                "phase": "translate",
                                "error_message": rec.reason,
                            }

                work_res = next_translation_work_item(
                    self.workspace_root,
                    run_id=self.config.run_id,
                    attempt=1,
                    include_glossary_context=False,
                )
                if work_res.status is not OperationStatus.OK:
                    return {
                        "status": "blocked",
                        "phase": "translate",
                        "error_message": work_res.reason,
                    }
                work_data = work_res.data
                if work_data.get("state") == "completed":
                    if self.streaming_qa_coordinator is not None:
                        drain_res = self.streaming_qa_coordinator.finish_and_drain()
                        drained_streaming_qa = True
                        if drain_res.get("status") in _PAUSE_STATUSES:
                            return {
                                "status": str(drain_res["status"]),
                                "phase": "translate",
                                "error_code": drain_res.get("error_code"),
                                "error_message": "Streaming QA paused on quota",
                            }
                    return {
                        "status": (
                            "completed"
                            if self.config.stop_after == "translate"
                            else "running"
                        ),
                        "phase": (
                            "translate"
                            if self.config.stop_after == "translate"
                            else "qa"
                        ),
                    }

                cid = int(work_data["chapter_id"])
                bstate = load_yaml_model(self.paths.state, BookState)
                raw_path = Path(work_data["raw_path"])
                raw_text = raw_path.read_text(encoding="utf-8")
                raw_cjk = count_cjk_chars(raw_text)

                is_seed = (
                    self.config.seed_chapters > 0 and cid <= self.config.seed_chapters
                )
                is_extreme = (
                    self.config.hybrid_max_local_cjk > 0
                    and raw_cjk > self.config.hybrid_max_local_cjk
                )
                paused = (
                    self._load_whole_pause(cid, raw_text) if self.balanced else None
                )
                if paused:
                    is_seed = paused[0] == "seed"
                    is_extreme = paused[0] == "extreme"
                if self.balanced:
                    self._state = None
                    self._part = None
                    if is_seed or is_extreme or paused:
                        self._state = BalancedChapter(
                            cid,
                            raw_text,
                            build_chapter_glossary_context(
                                self.workspace_root, cid, raw_text
                            ),
                            style_data,
                        )
                if (
                    is_seed
                    or is_extreme
                    or paused
                    or (self.easy and easy_locked_to_agy)
                ):
                    key = (
                        "seed"
                        if is_seed
                        else "extreme_length"
                        if is_extreme
                        else "locked_agy"
                        if (self.easy and easy_locked_to_agy)
                        else "chapter_escalated"
                    )
                    if not paused:
                        stat_key = "chapter_escalated" if key == "locked_agy" else key
                        self.hs["agy_chapters_routed"][stat_key] += 1
                    ok, stop = self._translate_full_chapter_via_agy(
                        chapter_id=cid,
                        work_data=work_data,
                        is_seed=is_seed,
                        is_extreme=is_extreme,
                        resume_attempt=paused[1] if paused else None,
                        snapshot_interval=snapshot_interval,
                    )
                    if stop is not None:
                        return stop
                    if ok:
                        self._append_chapter_log(
                            {"chapter_id": cid, "route": key, "raw_cjk": raw_cjk}
                        )
                        self.tracer.write_summary()
                        continue
                    return {
                        "status": "blocked",
                        "phase": "translate",
                        "error_message": f"chapter {cid} failed",
                    }

                mine_stop = self._maybe_mine_window(catalog, bstate, cid)
                if mine_stop is not None:
                    return mine_stop

                if self.balanced:
                    chapter_ctx = build_chapter_glossary_context(
                        self.workspace_root, cid, raw_text
                    )
                    self._state = BalancedChapter(
                        cid, raw_text, chapter_ctx, style_data
                    )
                    self._check_previous_collision(self._state)
                start_stop = self._ensure_llama_started()
                if start_stop is not None:
                    return start_stop

                reserve_err = self._reserve_attempt(cid)
                if reserve_err is not None:
                    return reserve_err

                # Single-shot vs balanced semantic chunking
                is_chunked = raw_cjk > self.config.hybrid_chunk_threshold_cjk
                chunks = (
                    split_chapter_into_semantic_chunks(
                        raw_text, target_cjk=self.config.hybrid_chunk_target_cjk
                    )
                    if is_chunked
                    and (not self.balanced or self._benchmark_prompt is not None)
                    else [raw_text]
                )
                prev_tail_chapter = ""
                prev_path_str = work_data.get("prev_translation_path")
                if prev_path_str and Path(prev_path_str).is_file():
                    previous = Path(prev_path_str).read_text(encoding="utf-8")
                    prev_tail_chapter = (
                        accepted_tail(previous, chapter_boundary=True)
                        if self.balanced
                        else previous[-CHAPTER_PREV_TAIL_CHARS:]
                    )

                if not self.balanced:
                    chapter_ctx = build_chapter_glossary_context(
                        self.workspace_root, cid, raw_text
                    )
                chapter_ctx_compact = _format_local_glossary_compact(chapter_ctx)
                translated_chunks: list[str] = []
                ch_adherence_warnings: list[dict[str, str]] = []
                ch_escalated_chunks = 0
                ch_repaired_chunks = 0
                need_full_agy = False
                prev_chunk_tail = prev_tail_chapter

                if self.observer:
                    self.observer(
                        "chapter",
                        self,
                        chapter=cid,
                        raw=raw_text,
                        chunks=chunks,
                        glossary=chapter_ctx_compact,
                        tail=prev_tail_chapter,
                        style=style_data,
                        chunked=is_chunked,
                    )
                is_easy_note = is_runtime_author_note(raw_text) if self.easy else False
                if self.balanced:
                    self._state.tail = prev_tail_chapter
                    stop = self._balanced_ranges(self._state, chunks)
                    if stop:
                        return stop
                    need_full_agy = not self._state.complete
                    translated_chunks = self._state.texts
                    ch_escalated_chunks = self._state.escalated
                    ch_repaired_chunks = self._state.repaired
                    is_chunked = len(translated_chunks) > 1
                elif self.easy:
                    prev_is_note = self._prev_easy_was_note
                    if not prev_is_note and cid > 1:
                        prev_ch = next(
                            (c for c in catalog.chapters if c.chapter_id == cid - 1),
                            None,
                        )
                        if prev_ch is not None:
                            prev_raw_p = self.paths.raw / prev_ch.raw_filename
                            if prev_raw_p.is_file():
                                try:
                                    prev_is_note = is_runtime_author_note(
                                        prev_raw_p.read_text(encoding="utf-8")
                                    )
                                except OSError:
                                    prev_is_note = False
                    (
                        translated_chunks,
                        ch_repaired_chunks,
                        ch_adherence_warnings,
                        need_full_agy,
                        stop,
                    ) = self._easy_ranges(
                        cid=cid,
                        raw_text=raw_text,
                        chapter_ctx=chapter_ctx,
                        prev_tail_chapter=prev_tail_chapter,
                        style_data=style_data,
                        style_tone=style_tone,
                        is_note=is_easy_note,
                        prev_is_note=prev_is_note,
                    )
                    if stop is not None:
                        if _is_pause_stop(stop):
                            self._release_attempt(cid)
                        return stop
                    is_chunked = len(translated_chunks) > 1
                for idx, chunk_raw in enumerate(
                    () if (self.balanced or self.easy) else chunks
                ):
                    self.hs["local_chunks"]["total"] += 1
                    ctx = build_chapter_glossary_context(
                        self.workspace_root, cid, chunk_raw
                    )
                    ctx_compact = _format_local_glossary_compact(ctx)
                    is_cont = idx > 0
                    if self.observer:
                        self.observer(
                            "chunk", self, index=idx, agy_tail=ch_escalated_chunks > 0
                        )
                    text, ver, repaired, stop = self._local_chunk(
                        cid,
                        chunk_raw,
                        ctx,
                        ctx_compact,
                        chapter_ctx_compact,
                        prev_chunk_tail,
                        is_cont,
                        is_chunked,
                        style_data,
                        style_tone,
                    )
                    if stop is not None:
                        if _is_pause_stop(stop):
                            self._release_attempt(cid)
                        return stop
                    ch_repaired_chunks += int(repaired)
                    if ver is not None:
                        chunk_missing_terms = ver.missing_terms
                    else:
                        ctx_yaml = _format_glossary_yaml(ctx)
                        esc_text, q_stop = self._escalate_chunk_to_agy(
                            chapter_id=cid,
                            chunk_idx=idx,
                            raw_chunk=chunk_raw,
                            glossary_yaml=ctx_yaml,
                            prev_tail_text=prev_chunk_tail,
                            is_continuation=is_cont,
                            style_data=style_data,
                        )
                        if q_stop is not None:
                            if _is_pause_stop(q_stop):
                                self._release_attempt(cid)
                            return q_stop
                        if esc_text is None:
                            need_full_agy = True
                            break
                        text = self._postprocess_chunk_text(
                            esc_text,
                            chapter_id=cid,
                            is_continuation=is_cont,
                            ctx=ctx,
                            raw_text=chunk_raw,
                        )
                        esc_ver = verify_chunk_translation(
                            chunk_raw,
                            text,
                            ctx,
                            is_continuation=is_cont,
                            style_tone=style_tone,
                            chapter_id=None if is_cont else cid,
                        )
                        if (
                            not esc_ver.ok
                            and esc_ver.length_ratio_ok
                            and 0 < len(esc_ver.bad_lines) <= MAX_SURGICAL_BAD_LINES
                        ):
                            self.hs["local_surgical_repairs"]["attempted"] += 1
                            repair_result, stop = self._call_local_with_crash_breaker(
                                lambda bl=esc_ver.bad_lines, cc=ctx_compact, mt=esc_ver.missing_terms, tl=text.splitlines(), rt=chunk_raw: (
                                    self.llama_runner.repair_lines(
                                        chapter_id=cid,
                                        bad_lines=bl,
                                        glossary_context_text=cc,
                                        style_data=style_data,
                                        missing_terms=mt or None,
                                        translated_lines=tl,
                                        raw_text=rt,
                                    )
                                )
                            )
                            if stop is not None:
                                if _is_pause_stop(stop):
                                    self._release_attempt(cid)
                                return stop
                            esc_patches, esc_rep_res = repair_result
                            self._record_local_invocation(
                                chapter_id=cid,
                                subphase="local_repair",
                                res=esc_rep_res,
                            )
                            if esc_patches:
                                text = _apply_line_patches(text, esc_patches)
                            text = self._postprocess_chunk_text(
                                text,
                                chapter_id=cid,
                                is_continuation=is_cont,
                                ctx=ctx,
                                raw_text=chunk_raw,
                            )
                            esc_ver = verify_chunk_translation(
                                chunk_raw,
                                text,
                                ctx,
                                is_continuation=is_cont,
                                style_tone=style_tone,
                                chapter_id=None if is_cont else cid,
                            )
                            if esc_ver.ok or _is_adherence_acceptable(
                                esc_ver, after_repair=True
                            ):
                                self.hs["local_surgical_repairs"]["succeeded"] += 1
                        if (
                            not esc_ver.header_ok
                            or not esc_ver.length_ratio_ok
                            or esc_ver.cjk_char_count > 0
                        ):
                            need_full_agy = True
                            break
                        chunk_missing_terms = esc_ver.missing_terms
                        ch_escalated_chunks += 1
                        self.hs["local_chunks"]["escalated_to_agy"] += 1

                    text, replaced_aliases = (
                        replace_residual_multiword_rejected_aliases(text, ctx)
                    )
                    if replaced_aliases > 0:
                        self.hs["residual_alias_replacements"] += replaced_aliases
                    if chunk_missing_terms:
                        remaining_missing = (
                            check_glossary_adherence(chunk_raw, text, ctx).missing_terms
                            if replaced_aliases > 0
                            else chunk_missing_terms
                        )
                        if remaining_missing:
                            ch_adherence_warnings.extend(remaining_missing)
                    if self.observer and not ch_escalated_chunks:
                        self.observer("accepted", self, text=text)
                    translated_chunks.append(text.strip())
                    prev_chunk_tail = text[-LOCAL_CHUNK_PREV_TAIL_CHARS:]

                local_attempt = self._attempt if self.balanced else 1
                if not need_full_agy:
                    joined = "\n\n".join(translated_chunks)
                    joined = normalize_cjk_punctuation(joined)
                    joined = normalize_staged_chapter_header(joined, cid)
                    staged_txt, staged_yaml = get_staging_paths(
                        self.paths,
                        cid,
                        run_id=self.config.run_id,
                        attempt=local_attempt,
                    )
                    staged_txt.parent.mkdir(parents=True, exist_ok=True)
                    if self.balanced:
                        staged_yaml.unlink(missing_ok=True)
                    atomic_write_text(staged_txt, joined)
                    try:
                        record = self._prepare_quality_record(cid, raw_text, joined)
                    except _Rejected:
                        need_full_agy = True
                if not need_full_agy:
                    v_res = verify_staged_chapter(
                        self.workspace_root,
                        cid,
                        run_id=self.config.run_id,
                        attempt=local_attempt,
                        staged_txt_path=staged_txt,
                    )
                    g_res = validate_staged_glossary_consistency(
                        self.workspace_root, cid, {}, joined, raw_path
                    )
                    if (
                        v_res.status is OperationStatus.OK
                        and g_res.status is OperationStatus.OK
                    ):
                        mon_rescued_to_agy = False
                        mon_hash = sha256(
                            canonical_chapter_text(joined, cid).encode("utf-8")
                        ).hexdigest()
                        if self.easy and r_store is not None:
                            mon_runner = self.easy_monitor_runner or (
                                self._make_easy_monitor_runner()
                                if self.agy_runner is not None
                                and hasattr(self.agy_runner, "open_translation_session")
                                else None
                            )
                            if mon_runner is not None:
                                mon_res, mon_stop = self._run_easy_milestone_monitor(
                                    cid=cid,
                                    raw_text=raw_text,
                                    joined_vi=joined,
                                    prom_hash=mon_hash,
                                    is_note=bool(is_easy_note),
                                    catalog=catalog,
                                    r_store=r_store,
                                    sc_dig=sc_dig,
                                    epoch=easy_epoch,
                                    official_count=easy_official_count,
                                    streak=easy_streak,
                                    first_fail=easy_first_fail,
                                    conf_pending=easy_conf_pending,
                                    monitor_runner=mon_runner,
                                )
                                if mon_stop is not None:
                                    if _is_pause_stop(mon_stop):
                                        self._release_attempt(cid)
                                    return mon_stop
                                easy_official_count = int(
                                    mon_res.get("official_count", easy_official_count)
                                )
                                easy_streak = int(
                                    mon_res.get("new_streak", easy_streak)
                                )
                                easy_conf_pending = mon_res.get("confirmation_pending")
                                if easy_streak == 1 and easy_first_fail is None:
                                    easy_first_fail = cid
                                elif easy_streak == 0:
                                    easy_first_fail = None
                                if mon_res.get("audit_triggered"):
                                    should_lock = bool(mon_res.get("should_lock"))
                                    orig_passed = bool(mon_res.get("original_passed"))
                                    r_store.append_audit(
                                        sc_dig,
                                        "easy_monitor_milestone",
                                        {
                                            "chapter_id": cid,
                                            "official_count": easy_official_count,
                                            "original_passed": orig_passed,
                                            "streak": easy_streak,
                                            "should_lock": should_lock,
                                        },
                                    )
                                    scope_upd: dict[str, Any] = {
                                        "audit_count": easy_official_count,
                                        "streak": easy_streak,
                                        "first_fail_chapter": easy_first_fail,
                                        "confirmation_pending": easy_conf_pending,
                                    }
                                    if should_lock:
                                        scope_upd["locked_engine"] = "agy"
                                        scope_upd["effective_engine"] = "agy"
                                        easy_locked_to_agy = True
                                    r_store.update_scope_state(sc_dig, scope_upd)
                                    r_store.write_projections(
                                        self.workspace_root, sc_dig
                                    )
                                    if should_lock:
                                        self.llama_manager.stop()
                                    if (
                                        not orig_passed
                                        and mon_res.get("status") == "ok"
                                    ):
                                        mon_rescued_to_agy = True
                        prom = (
                            None
                            if mon_rescued_to_agy
                            else promote_chapter_translation(
                                self.workspace_root,
                                cid,
                                run_id=self.config.run_id,
                                attempt=local_attempt,
                                staged_txt_path=staged_txt,
                                staged_yaml_path=staged_yaml,
                                snapshot_interval=snapshot_interval,
                                **({"quality_record": record} if record else {}),
                            )
                        )
                        if (
                            prom is not None
                            and self.balanced
                            and prom.status is not OperationStatus.OK
                            and not _generation_failure(prom)
                        ):
                            return _blocked(prom.reason)
                        if prom is not None and prom.status is OperationStatus.OK:
                            if self.balanced and self.observer:
                                self.observer(
                                    "balanced_chapter",
                                    self,
                                    chapter=cid,
                                    text=canonical_chapter_text(joined, cid),
                                    source_clean=not ch_escalated_chunks,
                                )
                            self._consecutive_crashes = 0
                            if self.balanced:
                                self._event(
                                    "deterministic",
                                    "promote",
                                    action="promote",
                                    accepted_with_warning=bool(record.findings),
                                )
                                self.hs["glossary_adherence_warnings"] += int(
                                    any(
                                        f["code"] == "glossary_adherence_missing"
                                        for f in record.findings
                                    )
                                )
                            elif ch_adherence_warnings:
                                self.hs["glossary_adherence_warnings"] += 1
                                record_adherence_warning(
                                    self.workspace_root, cid, ch_adherence_warnings
                                )
                            else:
                                clear_adherence_warning(self.workspace_root, cid)
                            if ch_escalated_chunks > 0:
                                self.hs["agy_chapters_routed"]["chunk_escalated"] += 1
                            bucket = "chunked" if is_chunked else "single_shot"
                            self.hs["local_chapters_promoted"][bucket] += 1
                            self._append_chapter_log(
                                {
                                    "chapter_id": cid,
                                    "route": bucket,
                                    "raw_cjk": raw_cjk,
                                    "chunks": len(translated_chunks)
                                    if self.balanced
                                    else len(chunks),
                                    "repaired_chunks": ch_repaired_chunks,
                                    "escalated_chunks": ch_escalated_chunks,
                                    "adherence_warnings": sum(
                                        f["count"]
                                        for f in record.findings
                                        if f["code"] == "glossary_adherence_missing"
                                    )
                                    if self.balanced
                                    else len(ch_adherence_warnings),
                                }
                            )
                            if self.easy and not mon_rescued_to_agy:
                                cur_state = load_yaml_model(self.paths.state, BookState)
                                if not cur_state.easy_revision_managed:
                                    cur_state = cur_state.model_copy(
                                        update={"easy_revision_managed": True}
                                    )
                                    atomic_write_yaml(self.paths.state, cur_state)
                                from dich_truyen_agent.orchestrator.routing_store import (
                                    RoutingStore,
                                    make_op_key,
                                )

                                active_store = r_store or RoutingStore(self.run_dir)
                                active_scope = sc_dig or (
                                    sha256(
                                        self.paths.source_scope.read_bytes()
                                    ).hexdigest()
                                    if self.paths.source_scope.is_file()
                                    else (
                                        sha256(
                                            self.paths.chapters.read_bytes()
                                        ).hexdigest()
                                        if self.paths.chapters.is_file()
                                        else ""
                                    )
                                )
                                prom_hash = sha256(
                                    canonical_chapter_text(joined, cid).encode("utf-8")
                                ).hexdigest()
                                op_k = make_op_key(
                                    active_scope,
                                    easy_epoch,
                                    cid,
                                    "easy_promote",
                                    1,
                                    sha256(raw_text.encode("utf-8")).hexdigest(),
                                )
                                active_store.reserve(
                                    op_k,
                                    {
                                        "scope_digest": active_scope,
                                        "epoch": easy_epoch,
                                        "chapter_id": cid,
                                        "phase": "easy_promote",
                                        "attempt": 1,
                                        "input_hash": sha256(
                                            raw_text.encode("utf-8")
                                        ).hexdigest(),
                                    },
                                )
                                active_store.finish(
                                    op_k,
                                    {
                                        "promotion_hash": prom_hash,
                                        "revision": str(
                                            self.config.hybrid_quality_revision
                                            or "easy-v2"
                                        ),
                                        "next_engine": (
                                            "agy" if easy_locked_to_agy else "hybrid"
                                        ),
                                    },
                                )
                                active_store.commit_chapter(
                                    op_k,
                                    {
                                        "scope_digest": active_scope,
                                        "chapter_id": cid,
                                        "epoch": easy_epoch,
                                        "promotion_hash": prom_hash,
                                        "effective_engine": (
                                            "agy" if easy_locked_to_agy else "hybrid"
                                        ),
                                        "audit_count": easy_official_count,
                                        "streak": easy_streak,
                                    },
                                )
                                if active_scope:
                                    active_store.write_projections(
                                        self.workspace_root, active_scope
                                    )
                                prov_path = self.paths.reports / "easy-provenance.json"
                                prov_data: dict[str, Any] = {}
                                if prov_path.is_file():
                                    try:
                                        loaded_prov = json.loads(
                                            prov_path.read_text(encoding="utf-8")
                                        )
                                        if isinstance(loaded_prov, dict):
                                            prov_data = loaded_prov
                                    except Exception:
                                        prov_data = {}
                                prov_data[str(cid)] = {
                                    "revision": str(
                                        self.config.hybrid_quality_revision or "easy-v2"
                                    ),
                                    "promoted_sha256": prom_hash,
                                    "is_note": bool(is_easy_note),
                                }
                                atomic_write_text(
                                    prov_path,
                                    json.dumps(prov_data, indent=2, sort_keys=True),
                                )
                                self._on_easy_chapter_promoted(
                                    cid=cid,
                                    text=canonical_chapter_text(joined, cid),
                                    prom_hash=prom_hash,
                                    is_note=bool(is_easy_note),
                                )
                                self._prev_easy_was_note = bool(is_easy_note)
                                if self.streaming_qa_coordinator is not None:
                                    from dich_truyen_agent.orchestrator.final_qa import (
                                        _load_glossary_summary,
                                    )

                                    gloss_excerpt, rejected_aliases = (
                                        _load_glossary_summary(
                                            self.workspace_root, raw_text
                                        )
                                    )
                                    self.streaming_qa_coordinator.enqueue_chapter(
                                        chapter_id=cid,
                                        raw=raw_text,
                                        vi=canonical_chapter_text(joined, cid),
                                        promoted_sha256=prom_hash,
                                        cjk=raw_cjk,
                                        revision=str(
                                            self.config.hybrid_quality_revision
                                            or "easy-v2"
                                        ),
                                        gloss_excerpt=gloss_excerpt,
                                        rejected_aliases=rejected_aliases,
                                        is_note=bool(is_easy_note),
                                    )
                                    self.streaming_qa_coordinator.commit_ready_batches()
                                    q_stop = (
                                        self.streaming_qa_coordinator.has_quota_stop()
                                    )
                                    if q_stop is not None:
                                        drain_res = self.streaming_qa_coordinator.finish_and_drain()
                                        drained_streaming_qa = True
                                        return {
                                            "status": str(
                                                drain_res.get("status")
                                                or q_stop.get("status")
                                                or "paused"
                                            ),
                                            "phase": "translate",
                                            "error_code": drain_res.get("error_code")
                                            or q_stop.get("error_code"),
                                            "error_message": "Streaming QA paused on quota",
                                        }
                            elif self.config.hybrid_glossary_mode == "local":
                                self._mine_local_chapter_glossary(cid, raw_text)
                            self.tracer.write_summary()
                            continue
                    elif self.balanced:
                        for check in (v_res, g_res):
                            if (
                                check.status is not OperationStatus.OK
                                and not _generation_failure(check)
                            ):
                                return _blocked(check.reason)
                    need_full_agy = True

                # Step 4: full-chapter agy retry ladder
                if self.balanced:
                    self._event(
                        "deterministic", "fallback", action="escalate", escalated=True
                    )
                self.hs["agy_chapters_routed"]["chapter_escalated"] += 1
                ok, stop = self._translate_full_chapter_via_agy(
                    chapter_id=cid,
                    work_data=work_data,
                    is_seed=False,
                    is_extreme=False,
                    snapshot_interval=snapshot_interval,
                )
                if stop is not None:
                    if not self.balanced and _is_pause_stop(stop):
                        self._release_attempt(cid)
                    return stop
                if not ok:
                    return {
                        "status": "blocked",
                        "phase": "translate",
                        "error_message": f"chapter {cid} failed hybrid pipeline and agy fallback",
                    }
                self._append_chapter_log(
                    {
                        "chapter_id": cid,
                        "route": "chapter_escalated",
                        "raw_cjk": raw_cjk,
                    }
                )
                self.tracer.write_summary()
        except _Collision as exc:
            return _blocked(str(exc), "glossary_alias_collision")
        finally:
            if self.streaming_qa_coordinator is not None and not drained_streaming_qa:
                self.streaming_qa_coordinator.finish_and_drain()
            self._close_aux_sessions()
            self.llama_manager.stop()
            self.tracer.write_summary()

    def _make_easy_monitor_runner(self) -> Any:
        from types import SimpleNamespace

        from dich_truyen_agent.orchestrator.runners.llama_server import (
            _extract_json_object,
        )

        monitor_settings = json.dumps(
            {
                "useG1Credits": False,
                "agentMode": "accept-edits",
                "toolPermission": "request-review",
                "allowNonWorkspaceAccess": False,
                "permissions": {
                    "allow": [],
                    "deny": [
                        "command(*)",
                        "mcp(*)",
                        "read_url(*)",
                        "execute_url(*)",
                        "write_file(*)",
                    ],
                },
            },
            separators=(",", ":"),
        )

        def _invoke(
            role: str, payload: dict[str, Any], *, model: str, use_g1_credits: bool
        ) -> Any:
            if role == "monitor":
                prompt = (
                    "Chấm kiểm tra chất lượng định kỳ chương tiểu thuyết Trung-Việt (thang 0..10). "
                    "Kiểm tra lỗi nghiêm trọng (dịch sai nghĩa, đảo phủ định, nhầm vai, sai tên riêng, "
                    "sai số/đơn vị, bỏ sót ý) và ngoặc 【…】->[…]. "
                    'Chỉ trả JSON nghiêm ngặt: {"role":"monitor","chapter_id":'
                    f'{payload.get("chapter_id")},"score":<float>,"errors":<int>,"brackets_ok":true|false,"note_passed":true|false}}.\n\n'
                    f"<source>\n{str(payload.get('source') or '')[:8000]}\n</source>\n\n"
                    f"<candidate>\n{str(payload.get('candidate') or '')[:16000]}\n</candidate>"
                )
            else:
                prompt = (
                    "Chấm xác nhận độc lập 3 đoạn trích tiểu thuyết Trung-Việt (thang 0..10). "
                    "Kiểm tra lỗi nghiêm trọng và ngoặc 【…】->[…]. "
                    'Chỉ trả JSON nghiêm ngặt: {"role":"confirm","passages":['
                    '{"chapter_id":<int>,"score":<float>,"errors":<int>,"brackets_ok":true|false}]}.\n\n'
                    + json.dumps(payload.get("samples") or [], ensure_ascii=False)
                )
            sess = self.agy_runner.open_translation_session(
                workspace=self.workspace_root,
                model=model,
                run_id=self.config.run_id,
                settings_json=monitor_settings,
                timeout_seconds=600,
                log_dir=self.run_dir / "harness",
            )
            try:
                turn = sess.send_turn(prompt, timeout_seconds=600)
            finally:
                try:
                    sess.close()
                except Exception:
                    pass
            if getattr(turn, "exit_code", 0) != 0:
                raise RuntimeError(
                    str(getattr(turn, "failure_detail", None) or "monitor turn failed")
                )
            data = turn.data if isinstance(getattr(turn, "data", None), dict) else {}
            raw_txt = str(
                data.get("response") or data.get("result") or data.get("text") or ""
            )
            extracted = _extract_json_object(raw_txt)
            dur = (
                (turn.ended_at - turn.started_at).total_seconds()
                if getattr(turn, "ended_at", None) and getattr(turn, "started_at", None)
                else 0.0
            )
            if self.tracer is not None and hasattr(self.tracer, "record_invocation"):
                try:
                    self.tracer.record_invocation(
                        {
                            "phase": "easy_monitor",
                            "subphase": role,
                            "chapter_id": payload.get("chapter_id"),
                            "backend": "agy",
                            "model": model,
                            "status": "ok",
                            "duration_seconds": max(0.0, dur),
                            "usage": data.get("usage")
                            if isinstance(data.get("usage"), dict)
                            else {},
                        }
                    )
                except Exception:
                    pass
            json_text = (
                json.dumps(extracted, ensure_ascii=False)
                if isinstance(extracted, dict)
                else raw_txt
            )
            return SimpleNamespace(
                text=json_text,
                usage=data.get("usage")
                if isinstance(data.get("usage"), dict)
                else None,
                elapsed_seconds=max(0.0, dur),
            )

        return _invoke

    def _load_easy_monitor_passages(
        self, catalog: ChapterCatalog, first_fail: int | None, current_cid: int
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        prov_path = self.paths.reports / "easy-provenance.json"
        if not prov_path.is_file():
            return [], []
        try:
            prov_map = json.loads(prov_path.read_text(encoding="utf-8"))
        except Exception:
            return [], []
        if not isinstance(prov_map, dict):
            return [], []
        by_id = {c.chapter_id: c for c in catalog.chapters}
        between: list[dict[str, Any]] = []
        prior: list[dict[str, Any]] = []
        boundary = int(first_fail) if first_fail is not None else 0
        for cid_str, info in sorted(
            prov_map.items(),
            key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0,
        ):
            if not str(cid_str).isdigit() or not isinstance(info, dict):
                continue
            cid = int(cid_str)
            if (
                cid >= current_cid
                or info.get("revision") not in SUPPORTED_EASY_REVISIONS
            ):
                continue
            if info.get("is_note"):
                continue
            ch = by_id.get(cid)
            if ch is None:
                continue
            rf = self.paths.raw / ch.raw_filename
            tf = self.paths.translations / ch.translation_filename
            if not rf.is_file() or not tf.is_file():
                continue
            try:
                item = {
                    "chapter_id": cid,
                    "is_note": False,
                    "agy_replaced": False,
                    "raw": rf.read_text(encoding="utf-8"),
                    "vi": tf.read_text(encoding="utf-8"),
                }
            except OSError:
                continue
            if cid > boundary:
                between.append(item)
            else:
                prior.append(item)
        return between, prior

    def _run_easy_milestone_monitor(
        self,
        *,
        cid: int,
        raw_text: str,
        joined_vi: str,
        prom_hash: str,
        is_note: bool,
        catalog: ChapterCatalog,
        r_store: Any,
        sc_dig: str,
        epoch: int,
        official_count: int,
        streak: int,
        first_fail: int | None,
        conf_pending: dict[str, Any] | None,
        monitor_runner: Any,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        from dich_truyen_agent.orchestrator.easy_monitor import monitor
        from dich_truyen_agent.orchestrator.quality_agent import (
            DEFAULT_REVIEW_MODEL,
            request_review,
        )
        from dich_truyen_agent.orchestrator.routing_store import make_op_key

        esc_model = (
            getattr(self.config, "escalation_model", None) or DEFAULT_REVIEW_MODEL
        )
        auto_wait_5h = bool(getattr(self.config, "quota_auto_wait_5h", True))
        src_hash = sha256(raw_text.encode("utf-8")).hexdigest()

        def _audit_cb(cand: dict[str, Any]) -> dict[str, Any]:
            op_k = make_op_key(sc_dig, epoch, cid, "monitor", 1, prom_hash)
            return request_review(
                r_store,
                op_k,
                "monitor",
                {
                    "scope_digest": sc_dig,
                    "epoch": epoch,
                    "chapter_id": cid,
                    "source_hash": src_hash,
                    "candidate_hash": prom_hash,
                    "is_note": is_note,
                    "source": raw_text[:8000],
                    "candidate": joined_vi[:16000],
                },
                runner=monitor_runner,
                guard=self.quota_guard,
                model=esc_model,
                auto_wait_5h=auto_wait_5h,
                tracer=self.tracer,
            )

        def _rescue_cb(cand: dict[str, Any]) -> dict[str, Any]:
            return {"status": "ok", "candidate": cand}

        def _confirm_cb(
            confirm_key: str, samples: list[dict[str, Any]]
        ) -> dict[str, Any]:
            enriched_samples: list[dict[str, Any]] = []
            by_id = {c.chapter_id: c for c in catalog.chapters}
            for s in samples:
                scid = int(s["chapter_id"])
                ch = by_id.get(scid)
                if ch is None:
                    return {"status": "ok", "result": {"missing_context": True}}
                rf = self.paths.raw / ch.raw_filename
                tf = self.paths.translations / ch.translation_filename
                if not rf.is_file() or not tf.is_file():
                    return {"status": "ok", "result": {"missing_context": True}}
                s_lines = [
                    ln.strip()
                    for ln in rf.read_text(encoding="utf-8").splitlines()
                    if ln.strip()
                ]
                t_lines = [
                    ln.strip()
                    for ln in tf.read_text(encoding="utf-8").splitlines()
                    if ln.strip()
                ]
                so = s.get("source_offset") or [0, len(s_lines)]
                to = s.get("target_offset") or [0, len(t_lines)]
                enriched_samples.append(
                    {
                        "chapter_id": scid,
                        "source": "\n".join(s_lines[int(so[0]) : int(so[1])]),
                        "candidate": "\n".join(t_lines[int(to[0]) : int(to[1])]),
                    }
                )
            return request_review(
                r_store,
                confirm_key,
                "confirm",
                {
                    "scope_digest": sc_dig,
                    "epoch": epoch,
                    "chapter_id": cid,
                    "sample_ids": [int(s["chapter_id"]) for s in samples],
                    "samples": enriched_samples,
                },
                runner=monitor_runner,
                guard=self.quota_guard,
                model=esc_model,
                auto_wait_5h=auto_wait_5h,
                tracer=self.tracer,
            )

        between: list[dict[str, Any]] = []
        prior: list[dict[str, Any]] = []
        if streak >= 1 and (official_count + 1) % 20 == 0:
            between, prior = self._load_easy_monitor_passages(catalog, first_fail, cid)

        mon_res = monitor(
            {
                "chapter_id": cid,
                "official": True,
                "is_note": is_note,
                "local_failed": False,
                "already_rescued": False,
                "candidate_hash": prom_hash,
            },
            {
                "official_count": official_count,
                "streak": streak,
                "first_fail_chapter": first_fail,
                "confirmation_pending": conf_pending,
            },
            {
                "store": r_store,
                "scope_digest": sc_dig,
                "epoch": epoch,
                "monitor_audit": _audit_cb,
                "monitor_rescue": _rescue_cb,
                "between_passages": between,
                "prior_passages": prior,
                "confirm": _confirm_cb,
            },
        )
        if mon_res.get("status") in ("paused", "quota_wait_5h"):
            return mon_res, {
                "status": mon_res["status"],
                "phase": "translate",
                "error_code": mon_res.get("error_code"),
                "error_message": f"easy_monitor stopped at chapter {cid}",
            }
        return mon_res, None

    def _mine_local_chapter_glossary(self, chapter_id: int, raw_text: str) -> None:
        try:
            glossary = _load_glossary(self.paths)
            rejected = load_rejected_candidates(self.workspace_root)
            title_terms = self._excluded_book_title_terms()
            cjk_title = next(iter(title_terms), None)
            clean_raw = _strip_leading_book_title_header(raw_text, cjk_title)
            cands = extract_window_glossary_candidates(
                [clean_raw],
                existing_terms=set(glossary.terms.keys()) | title_terms,
                rejected_terms=rejected,
            )
            balanced = self.balanced and self._benchmark_prompt is None
            extras = set()
            cap = self.config.hybrid_glossary_batch_candidates
            if balanced and len(cands) < cap:
                extra = rare_name_candidates(
                    [clean_raw],
                    excluded=set(glossary.terms)
                    | title_terms
                    | rejected
                    | {c.term for c in cands},
                    limit=cap - len(cands),
                )
                extras = {c.term for c in extra}
                cands.extend(extra)
            batch = cands[:cap]
            if not batch:
                return
            terms, new_rej, res = self.llama_runner.extract_glossary_local(
                chapter_id=chapter_id,
                candidates=[c.to_dict() for c in batch],
                existing_glossary_text="",
                **({"balanced": True} if balanced else {}),
            )
            self._record_local_invocation(
                chapter_id=chapter_id, subphase="local_glossary", res=res
            )
            if balanced:
                gm = self.hs["glossary_windows_mined"]
                gm["windows"] += 1
                gm["candidates_sent"] += len(batch)
                gm["extra_sent"] = gm.get("extra_sent", 0) + len(extras)
                terms, new_rej = filter_batch(batch, extras, terms, new_rej, gm)
                gm["terms_accepted"] += len(terms)
                gm["candidates_rejected"] += len(new_rej)
            new_only = {k: v for k, v in terms.items() if k not in glossary.terms}
            if new_only:
                merged, _ = prepare_glossary_merge(
                    self.workspace_root, chapter_id, new_only
                )
                atomic_write_yaml(self.paths.glossary, merged)
                clear_glossary_caches()
            if new_rej:
                append_rejected_candidates(self.workspace_root, new_rej)
        except Exception:
            self.hs["glossary_windows_mined"]["warnings"] += 1
