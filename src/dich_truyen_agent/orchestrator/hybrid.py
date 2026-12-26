from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
from typing import Any

import yaml

from dich_truyen_agent.glossary import (
    _load_glossary,
    build_chapter_glossary_context,
    clear_glossary_caches,
    prepare_glossary_merge,
    validate_staged_glossary_consistency,
    write_chapter_glossary_context,
)
from dich_truyen_agent.models import (
    BookState,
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
    is_chapter_in_mined_window,
    load_rejected_candidates,
    record_mined_window,
)
from dich_truyen_agent.orchestrator.hybrid_quality import (
    ChunkVerificationResult,
    canonicalize_glossary_orthography,
    check_glossary_adherence,
    clear_adherence_warning,
    normalize_chunk_quotes,
    normalize_hybrid_chunk0_header,
    normalize_scene_dividers,
    record_adherence_warning,
    replace_residual_multiword_rejected_aliases,
    split_chapter_into_semantic_chunks,
    strip_duplicate_continuation_header,
    verify_chunk_translation,
)
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.quota import (
    UltraQuotaGuard,
    is_quota_exhaustion_error,
)
from dich_truyen_agent.orchestrator.runners import resolve_model_for_phase
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerCrashError,
    LlamaServerManager,
    LlamaServerRunner,
    LlamaServerUnavailableError,
    _format_style_block,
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
    ) -> None:
        self.observer = observer
        self.config = config
        self.workspace_root = Path(workspace_root)
        self.paths = workspace_paths(
            self.workspace_root.parent, self.workspace_root.name
        )
        self.run_dir = Path(run_dir)
        self.tracer = tracer
        self.journal = journal
        self.agy_runner = agy_runner
        self.quota_guard = quota_guard
        self.llama_manager = llama_manager or LlamaServerManager(
            base_url=config.llama_url,
            llama_bin=config.llama_bin,
            llama_model=config.llama_model,
            llama_mtp_model=config.llama_mtp_model,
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
            self.journal.reserve(
                self.config.run_id,
                f"chapter_{chapter_id}",
                limit=self._attempt_limit(),
            )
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
        try:
            self.llama_manager.start()
            self._llama_started = True
            return None
        except LlamaServerUnavailableError as exc:
            return {
                "status": "blocked",
                "phase": "translate",
                "error_code": "llama_server_unavailable",
                "error_message": str(exc),
            }
        except LlamaServerCrashError as exc:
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
    ) -> None:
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
        if self.observer:
            self.observer("call", self, inv=inv, res=res)
        self.tracer.record_invocation(inv)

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
    ) -> None:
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
        if self.observer:
            self.observer("call", self, inv=inv)
        self.tracer.record_invocation(inv)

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
        self, fn: Any
    ) -> tuple[Any, dict[str, Any] | None]:
        restarted = False
        while True:
            try:
                return fn(), None
            except LlamaServerCrashError as exc:
                if self.observer:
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
        self._record_agy_invocation(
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

    def _translate_full_chapter_via_agy(
        self,
        *,
        chapter_id: int,
        work_data: dict[str, Any],
        is_seed: bool,
        is_extreme: bool,
        snapshot_interval: int = 50,
    ) -> tuple[bool, dict[str, Any] | None]:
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
        start_attempt = (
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
            q_stop = self._check_agy_quota("translate", model)
            if q_stop is not None:
                return False, q_stop
            reserve_err = self._reserve_attempt(chapter_id)
            if reserve_err is not None:
                return False, reserve_err
            staged_txt, staged_yaml = get_staging_paths(
                self.paths, chapter_id, run_id=self.config.run_id, attempt=attempt
            )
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
                sess = self.agy_runner.open_translation_session(
                    workspace=self.workspace_root,
                    model=model,
                    run_id=self.config.run_id,
                    timeout_seconds=self.config.translation_timeout_seconds,
                )
                try:
                    res = sess.send_turn(
                        prompt, timeout_seconds=self.config.translation_timeout_seconds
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
            if turn_ok and staged_txt.is_file():
                prom = promote_chapter_translation(
                    self.workspace_root,
                    chapter_id,
                    run_id=self.config.run_id,
                    attempt=attempt,
                    staged_txt_path=staged_txt,
                    staged_yaml_path=staged_yaml,
                    snapshot_interval=snapshot_interval,
                )
                if prom.status is OperationStatus.OK:
                    clear_adherence_warning(self.workspace_root, chapter_id)
                    self._record_agy_invocation(
                        "chapter_translation",
                        res,
                        model=model,
                        chapter_id=chapter_id,
                        attempt=attempt,
                        status="promoted",
                    )
                    return True, None
                last_err = prom.reason
                self._record_agy_invocation(
                    "chapter_translation",
                    res,
                    model=model,
                    chapter_id=chapter_id,
                    attempt=attempt,
                    status="promote_failed",
                    failure_reason=prom.reason,
                )
            else:
                err_detail = _combine_error_text(res)
                rq_stop = (
                    self._handle_reactive_quota_error("translate", res, model=model)
                    if not turn_ok
                    else None
                )
                if rq_stop is not None:
                    self._record_agy_invocation(
                        "chapter_translation",
                        res,
                        model=model,
                        chapter_id=chapter_id,
                        attempt=attempt,
                        status="quota_exhausted",
                        failure_reason=err_detail,
                    )
                    self._release_attempt(chapter_id)
                    return False, rq_stop
                last_err = err_detail or (
                    "staged translation file missing" if turn_ok else "turn failed"
                )
                self._record_agy_invocation(
                    "chapter_translation",
                    res,
                    model=model,
                    chapter_id=chapter_id,
                    attempt=attempt,
                    status="failed",
                    failure_reason=last_err,
                )
        return False, {
            "status": "blocked",
            "phase": "translate",
            "error_message": f"chapter {chapter_id} failed all agy fallback attempts",
        }

    def _maybe_mine_window(
        self, catalog: ChapterCatalog, bstate: BookState, current_cid: int
    ) -> dict[str, Any] | None:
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
        gm["candidates_sent"] += stats["candidates_sent"]
        gm["terms_accepted"] += stats["terms_accepted"]
        gm["candidates_rejected"] += stats["candidates_rejected"]
        gm["warnings"] += stats["warnings"]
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
            (patches, rep_res), stop = self._call_local_with_crash_breaker(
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
        project_root = find_project_root(self.workspace_root)
        try:
            snapshot_interval = TranslationSettings(
                _env_file=project_root / ".env"
            ).glossary_snapshot_interval
        except Exception:
            snapshot_interval = 50
        style_data = self._load_style_data()
        style_tone = str(style_data.get("tone") or "")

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
                if is_seed or is_extreme:
                    key = "seed" if is_seed else "extreme_length"
                    self.hs["agy_chapters_routed"][key] += 1
                    ok, stop = self._translate_full_chapter_via_agy(
                        chapter_id=cid,
                        work_data=work_data,
                        is_seed=is_seed,
                        is_extreme=is_extreme,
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
                    else [raw_text]
                )
                prev_tail_chapter = ""
                prev_path_str = work_data.get("prev_translation_path")
                if prev_path_str and Path(prev_path_str).is_file():
                    prev_tail_chapter = Path(prev_path_str).read_text(encoding="utf-8")[
                        -CHAPTER_PREV_TAIL_CHARS:
                    ]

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
                for idx, chunk_raw in enumerate(chunks):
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
                            (esc_patches, esc_rep_res), stop = (
                                self._call_local_with_crash_breaker(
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
                            )
                            if stop is not None:
                                if _is_pause_stop(stop):
                                    self._release_attempt(cid)
                                return stop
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

                if not need_full_agy:
                    joined = "\n\n".join(translated_chunks)
                    joined = normalize_cjk_punctuation(joined)
                    joined = normalize_staged_chapter_header(joined, cid)
                    staged_txt, staged_yaml = get_staging_paths(
                        self.paths, cid, run_id=self.config.run_id, attempt=1
                    )
                    staged_txt.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_text(staged_txt, joined)
                    v_res = verify_staged_chapter(
                        self.workspace_root,
                        cid,
                        run_id=self.config.run_id,
                        attempt=1,
                        staged_txt_path=staged_txt,
                    )
                    g_res = validate_staged_glossary_consistency(
                        self.workspace_root, cid, {}, joined, raw_path
                    )
                    if (
                        v_res.status is OperationStatus.OK
                        and g_res.status is OperationStatus.OK
                    ):
                        prom = promote_chapter_translation(
                            self.workspace_root,
                            cid,
                            run_id=self.config.run_id,
                            attempt=1,
                            staged_txt_path=staged_txt,
                            staged_yaml_path=staged_yaml,
                            snapshot_interval=snapshot_interval,
                        )
                        if prom.status is OperationStatus.OK:
                            self._consecutive_crashes = 0
                            if ch_adherence_warnings:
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
                                    "chunks": len(chunks),
                                    "repaired_chunks": ch_repaired_chunks,
                                    "escalated_chunks": ch_escalated_chunks,
                                    "adherence_warnings": len(ch_adherence_warnings),
                                }
                            )
                            if self.config.hybrid_glossary_mode == "local":
                                self._mine_local_chapter_glossary(cid, raw_text)
                            self.tracer.write_summary()
                            continue
                    need_full_agy = True

                # Step 4: full-chapter agy retry ladder
                self.hs["agy_chapters_routed"]["chapter_escalated"] += 1
                ok, stop = self._translate_full_chapter_via_agy(
                    chapter_id=cid,
                    work_data=work_data,
                    is_seed=False,
                    is_extreme=False,
                    snapshot_interval=snapshot_interval,
                )
                if stop is not None:
                    if _is_pause_stop(stop):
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
        finally:
            self._close_aux_sessions()
            self.llama_manager.stop()
            self.tracer.write_summary()

    def _mine_local_chapter_glossary(self, chapter_id: int, raw_text: str) -> None:
        try:
            glossary = _load_glossary(self.paths)
            rejected = load_rejected_candidates(self.workspace_root)
            cands = extract_window_glossary_candidates(
                [raw_text],
                existing_terms=set(glossary.terms.keys()),
                rejected_terms=rejected,
            )
            if not cands:
                return
            terms, new_rej, res = self.llama_runner.extract_glossary_local(
                chapter_id=chapter_id,
                candidates=[
                    c.to_dict()
                    for c in cands[: self.config.hybrid_glossary_batch_candidates]
                ],
                existing_glossary_text="",
            )
            self._record_local_invocation(
                chapter_id=chapter_id, subphase="local_glossary", res=res
            )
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
