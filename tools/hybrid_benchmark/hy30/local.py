"""BenchPipeline: explicit Hy-MT3 hooks, strict local_only cloud blocking, and D/L capture."""

from __future__ import annotations

from hashlib import sha256
import re
from typing import Any

from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
from dich_truyen_agent.orchestrator.runners.llama_server import LocalCompletionResult

from .prompt import (
    R_MODES,
    build_t_prompt,
    glossary_context_to_dict,
    render_note_repair,
    research_echo,
    select_t_terms,
)
from .runtime import sampler as branch_sampler
from .spans import (
    INITIAL_H3_CAP_CJK,
    MAX_OUTPUT_TOKENS,
    fit_span_prompt,
    fits,
    generate_span_with_single_split,
    plan_t_spans,
    split_span_once,
)


def _sha256_text(text: str) -> str:
    return sha256((text or "").encode("utf-8")).hexdigest()


class BenchPipeline(HybridTranslationPipeline):
    """Benchmark subclass isolating local G/T translation and recording D/L/H0 lineage."""

    def __init__(
        self,
        *,
        local_only: bool,
        profile: dict[str, Any] | None = None,
        capture: Any = None,
        **kwargs: Any,
    ) -> None:
        self.profile = dict(profile or {})
        self.capture = capture
        if local_only:
            kwargs["agy_runner"] = None
            kwargs["streaming_qa_coordinator"] = None
            kwargs["easy_monitor_runner"] = None
        super().__init__(**kwargs)
        self.local_only = bool(local_only)
        if self.local_only:
            self.easy_monitor_runner = None
        self._last_promoted_hashes: dict[int, str] = {}

    def _emit(self, event: str, payload: dict[str, Any]) -> None:
        if callable(self.capture):
            self.capture(event, payload)

    def _is_t_branch(self) -> bool:
        return self.profile.get("branch") == "T"

    def _effective_sampler(self) -> dict[str, Any]:
        if isinstance(self.profile.get("sampler"), dict):
            return dict(self.profile["sampler"])
        return branch_sampler(self.profile.get("branch", "G"))

    def _easy_ranges(self, **kwargs):
        result = super()._easy_ranges(**kwargs)
        if self.profile.get("mode") not in R_MODES or not result[0]:
            return result
        source = kwargs["raw_text"]
        text = "\n".join(result[0])
        glossary = glossary_context_to_dict(kwargs["chapter_ctx"])
        echo = research_echo(source, text, glossary, kwargs["prev_tail_chapter"])
        source_pairs = re.findall(r"【([^】]*)】", source)
        target_pairs = re.findall(r"\[([^\]]*)\]", text)

        def numbers(items):
            return [re.findall(r"[0-9]+", item) for item in items]

        reason = echo or (
            "bracket_count" if len(source_pairs) != len(target_pairs) else None
        )
        self._emit(
            "research_validation",
            {
                "chapter_id": kwargs["cid"],
                "reason": reason,
                "source_pairs": len(source_pairs),
                "target_pairs": len(target_pairs),
                "numeric_warning": numbers(source_pairs) != numbers(target_pairs),
            },
        )
        if reason:
            return (
                [],
                result[1],
                result[2],
                False,
                {
                    "status": "blocked",
                    "phase": "translate",
                    "error_code": "missing_local",
                    "error_message": reason,
                },
            )
        return result

    # --- Strict cloud blocks when local_only=True ---

    def _translate_full_chapter_via_agy(self, **kwargs: Any):
        if self.local_only:
            return False, {
                "status": "blocked",
                "phase": "translate",
                "error_code": "missing_local",
            }
        return super()._translate_full_chapter_via_agy(**kwargs)

    def _escalate_chunk_to_agy(self, *args: Any, **kwargs: Any):
        if self.local_only:
            return (
                "",
                None,
                {
                    "status": "blocked",
                    "phase": "translate",
                    "error_code": "missing_local",
                },
            )
        return super()._escalate_chunk_to_agy(*args, **kwargs)

    def _maybe_mine_window(self, *args: Any, **kwargs: Any):
        if self.local_only:
            return None
        return super()._maybe_mine_window(*args, **kwargs)

    # --- T branch planning / continuation / generation / note retry ---

    def _plan_easy_spans(
        self,
        *,
        cid: int,
        raw_text: str,
        prompt_ctx: dict[str, Any],
        slot: int,
    ) -> list[dict[str, Any]]:
        if not self._is_t_branch():
            return super()._plan_easy_spans(
                cid=cid, raw_text=raw_text, prompt_ctx=prompt_ctx, slot=slot
            )
        cap = int(self.profile.get("cap") or INITIAL_H3_CAP_CJK)
        planned = plan_t_spans(raw_text, cap_cjk=cap, local_only=self.local_only)
        if planned["status"] != "local":
            return [
                {
                    "route": "agy",
                    "reason": planned["reason"],
                    "span": (0, len(raw_text)),
                }
            ]
        mode = str(self.profile.get("mode") or "H3")
        t_slot = int(self.profile.get("slot") or slot)
        count_fn = self.profile.get("count_prompt")
        out: list[dict[str, Any]] = []

        def _fit_or_split(
            span_lo: int, span_hi: int, is_first: bool, depth: int = 0
        ) -> list[dict[str, Any]]:
            span_raw = raw_text[span_lo:span_hi]
            if callable(count_fn) and (is_first or depth > 0):
                fitted = fit_span_prompt(
                    mode=mode,
                    raw_span=span_raw,
                    chapter_ctx=prompt_ctx.get("glossary") or {},
                    style=prompt_ctx.get("style") or {},
                    tail=str(prompt_ctx.get("tail") or "") if is_first else "",
                    slot=t_slot,
                    count_prompt=count_fn,
                    note=bool(prompt_ctx.get("note", False)),
                    previous_note=bool(prompt_ctx.get("prev_is_note", False)),
                )
                if not fitted["fits"]:
                    # Try shrinking the span at a safe boundary before escalating (I7).
                    halves = split_span_once(raw_text, (span_lo, span_hi))
                    if halves is not None and depth < 3:
                        left, right = halves
                        left_plans = _fit_or_split(
                            left[0], left[1], is_first, depth + 1
                        )
                        right_plans = _fit_or_split(
                            right[0], right[1], False, depth + 1
                        )
                        if any(
                            p["route"] != "local" for p in (*left_plans, *right_plans)
                        ):
                            return [
                                {
                                    "route": "agy",
                                    "reason": fitted.get(
                                        "reason", "needs_smaller_span"
                                    ),
                                    "span": (span_lo, span_hi),
                                }
                            ]
                        return [*left_plans, *right_plans]
                    return [
                        {
                            "route": "agy",
                            "reason": fitted.get("reason", "needs_smaller_span"),
                            "span": (span_lo, span_hi),
                        }
                    ]
                messages = fitted["messages"]
            else:
                messages, _meta = build_t_prompt(
                    mode,
                    span_raw,
                    prompt_ctx.get("glossary") or {},
                    prompt_ctx.get("style") or {},
                    str(prompt_ctx.get("tail") or ""),
                    note=bool(prompt_ctx.get("note", False)),
                    previous_note=bool(prompt_ctx.get("prev_is_note", False)),
                )
            return [
                {
                    "route": "local",
                    "span": (span_lo, span_hi),
                    "messages": messages,
                    "max_tokens": MAX_OUTPUT_TOKENS,
                    "raw_text_full": raw_text,
                    "prompt_ctx": prompt_ctx,
                }
            ]

        for idx, (lo, hi) in enumerate(planned["spans"]):
            pieces = _fit_or_split(lo, hi, idx == 0)
            if any(p["route"] != "local" for p in pieces):
                return pieces[:1]
            out.extend(pieces)
        return out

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
        if not self._is_t_branch():
            return super()._render_easy_continuation(
                chunk_raw=chunk_raw,
                cid=cid,
                prompt_ctx=prompt_ctx,
                prev_chunk_vi=prev_chunk_vi,
                slot=slot,
                span_plan=span_plan,
            )
        mode = str(self.profile.get("mode") or "H3")
        t_slot = int(self.profile.get("slot") or slot)
        count_fn = self.profile.get("count_prompt")
        if callable(count_fn):
            fitted = fit_span_prompt(
                mode=mode,
                raw_span=chunk_raw,
                chapter_ctx=prompt_ctx.get("glossary") or {},
                style=prompt_ctx.get("style") or {},
                tail=str(prompt_ctx.get("tail") or ""),
                slot=t_slot,
                count_prompt=count_fn,
                note=bool(prompt_ctx.get("note", False)),
                previous_note=bool(prompt_ctx.get("prev_is_note", False)),
                continuation=True,
                prev_chunk_vi=prev_chunk_vi,
            )
            if not fitted["fits"]:
                return {
                    "route": "agy",
                    "reason": fitted.get("reason", "needs_smaller_span"),
                }
            messages = fitted["messages"]
        else:
            messages, _meta = build_t_prompt(
                mode,
                chunk_raw,
                prompt_ctx.get("glossary") or {},
                prompt_ctx.get("style") or {},
                "",
                note=bool(prompt_ctx.get("note", False)),
                previous_note=bool(prompt_ctx.get("prev_is_note", False)),
                continuation=True,
                prev_chunk_vi=prev_chunk_vi,
            )
        return {
            "route": "local",
            "span": span_plan["span"],
            "messages": messages,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "raw_text_full": span_plan.get("raw_text_full", chunk_raw),
            "prompt_ctx": prompt_ctx,
        }

    def _generate_easy_span(
        self,
        *,
        cid: int,
        active_plan: dict[str, Any],
        chunk_raw: str,
        is_cont: bool,
        is_note: bool,
        style_data: dict[str, Any],
        ctx_chunk: Any,
        prev_tail: str,
    ) -> tuple[Any, dict[str, Any] | None]:
        if not self._is_t_branch():
            return super()._generate_easy_span(
                cid=cid,
                active_plan=active_plan,
                chunk_raw=chunk_raw,
                is_cont=is_cont,
                is_note=is_note,
                style_data=style_data,
                ctx_chunk=ctx_chunk,
                prev_tail=prev_tail,
            )
        samp = self._effective_sampler()
        mode = str(self.profile.get("mode") or "H3")
        seed = self.profile.get("seed")
        span = active_plan.get("span") or (0, len(chunk_raw))
        full_raw = active_plan.get("raw_text_full") or chunk_raw
        prompt_ctx = active_plan.get("prompt_ctx") or {}
        stop_holder: list[dict[str, Any]] = []
        last_res: list[LocalCompletionResult] = []
        echo_retried = False

        def _gen(sub_span: tuple[int, int], sub_tail: str) -> dict[str, Any]:
            nonlocal echo_retried
            if sub_span == span and not last_res:
                msgs = active_plan["messages"]
            else:
                sub_raw = full_raw[sub_span[0] : sub_span[1]]
                count_fn = self.profile.get("count_prompt")
                t_slot = int(self.profile.get("slot") or 8192)
                sub_cont = is_cont or (sub_span != span and sub_span[0] > span[0])
                if callable(count_fn):
                    fitted = fit_span_prompt(
                        mode=mode,
                        raw_span=sub_raw,
                        chapter_ctx=ctx_chunk,
                        style=style_data,
                        tail="" if sub_cont else sub_tail,
                        slot=t_slot,
                        count_prompt=count_fn,
                        note=is_note,
                        previous_note=bool(prompt_ctx.get("prev_is_note", False)),
                        continuation=sub_cont,
                        prev_chunk_vi=sub_tail if sub_cont else "",
                    )
                    if not fitted["fits"]:
                        stop_holder.append(
                            {
                                "status": "blocked",
                                "phase": "translate",
                                "error_code": "missing_local",
                                "error_message": fitted.get(
                                    "reason", "needs_smaller_span"
                                ),
                            }
                        )
                        return {
                            "content": "",
                            "finish_reason": "error",
                            "truncated": False,
                            "completion_tokens": 0,
                        }
                    msgs = fitted["messages"]
                else:
                    msgs, _meta = build_t_prompt(
                        mode,
                        sub_raw,
                        ctx_chunk,
                        style_data,
                        "" if is_cont else sub_tail,
                        note=is_note,
                        previous_note=bool(prompt_ctx.get("prev_is_note", False)),
                        continuation=sub_cont,
                        prev_chunk_vi=sub_tail,
                    )

            def complete(messages):
                return self._call_local_with_crash_breaker(
                    lambda: self.llama_runner._chat_complete(  # noqa: SLF001
                        messages,
                        max_tokens=MAX_OUTPUT_TOKENS,
                        temperature=samp["temperature"],
                        top_p=samp["top_p"],
                        top_k=samp["top_k"],
                        min_p=samp["min_p"],
                        repeat_penalty=samp.get("repeat_penalty"),
                        seed=seed,
                        cache_prompt=True,
                        logit_bias=self.llama_runner._ensure_cjk_logit_bias(),  # noqa: SLF001
                    )
                )

            res, stop = complete(msgs)
            if stop is None and mode in R_MODES:
                sub_raw = full_raw[slice(*sub_span)]
                glossary = glossary_context_to_dict(ctx_chunk)
                echo = research_echo(sub_raw, res.content, glossary, sub_tail)
                self._research_attempt(cid, sub_span, sub_raw, res, echo)
                if echo and not echo_retried:
                    echo_retried = True
                    retry, _ = build_t_prompt(
                        mode,
                        sub_raw,
                        ctx_chunk,
                        style_data,
                        sub_tail,
                        note=is_note,
                        previous_note=bool(prompt_ctx.get("prev_is_note")),
                        continuation=is_cont or sub_span[0] > span[0],
                        prev_chunk_vi=sub_tail,
                        compact=True,
                    )
                    count_fn = self.profile.get("count_prompt")
                    if callable(count_fn) and fits(
                        count_fn(retry), int(self.profile["slot"])
                    ):
                        last_res.append(res)
                        res, stop = complete(retry)
                        if stop is None:
                            echo = research_echo(
                                sub_raw, res.content, glossary, sub_tail
                            )
                            self._research_attempt(cid, sub_span, sub_raw, res, echo)
                if stop is None and echo:
                    stop = {
                        "status": "blocked",
                        "phase": "translate",
                        "error_code": "missing_local",
                        "error_message": echo,
                    }
            if stop is not None:
                stop_holder.append(stop)
                return {
                    "content": "",
                    "finish_reason": "error",
                    "truncated": False,
                    "completion_tokens": 0,
                }
            last_res.append(res)
            return {
                "content": res.content,
                "finish_reason": res.finish_reason,
                "truncated": res.truncated,
                "completion_tokens": res.completion_tokens,
            }

        outcome = generate_span_with_single_split(
            full_raw,
            span,
            _gen,
            initial_tail=prev_tail,
            source_aware=mode in R_MODES,
        )
        self._emit(
            "t_span_attempts",
            {
                "chapter_id": cid,
                "span": list(span),
                "split_used": bool(outcome["split_used"]),
                "attempt_count": len(outcome["attempts"]),
                "reason": outcome.get("reason"),
            },
        )
        if stop_holder:
            return None, stop_holder[0]
        if outcome["status"] != "ok":
            return None, {
                "status": "blocked",
                "phase": "translate",
                "error_code": "missing_local",
                "error_message": outcome.get("reason", "truncated_span"),
            }
        # Combine attempt telemetry while preserving the spliced content.
        combined_prompt = sum(r.prompt_tokens for r in last_res)
        combined_completion = sum(r.completion_tokens for r in last_res)
        combined_wall = round(sum(r.wall_seconds for r in last_res), 3)
        base = last_res[-1]
        merged = LocalCompletionResult(
            content=outcome["text"],
            wall_seconds=combined_wall,
            prompt_tokens=combined_prompt,
            completion_tokens=combined_completion,
            decode_tok_per_s=base.decode_tok_per_s,
            draft_total=sum(r.draft_total for r in last_res),
            draft_accepted=sum(r.draft_accepted for r in last_res),
            cached_tokens=sum(r.cached_tokens for r in last_res),
            raw_usage=dict(base.raw_usage),
            finish_reason=base.finish_reason,
            truncated=False,
            requested_max_tokens=MAX_OUTPUT_TOKENS,
        )
        return merged, None

    def _research_attempt(self, cid, span, source, result, echo):
        import unicodedata

        self._emit(
            "research_attempt",
            {
                "chapter_id": cid,
                "span": list(span),
                "echo": echo,
                "finish_reason": result.finish_reason,
                "truncated": result.truncated,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "seconds": result.wall_seconds,
                "hash": _sha256_text(result.content),
                "source_end": unicodedata.category(source.rstrip()[-1:])
                if source.strip()
                else None,
                "target_end": unicodedata.category(result.content.rstrip()[-1:])
                if result.content.strip()
                else None,
                "source_pairs": source.count("【"),
                "target_pairs": result.content.count("【") + result.content.count("["),
            },
        )

    def _retry_easy_note(
        self,
        *,
        cid: int,
        chunk_raw: str,
        note_guidance: str,
        style_data: dict[str, Any],
        ctx_chunk: Any,
    ) -> tuple[Any, dict[str, Any] | None]:
        if not self._is_t_branch():
            return super()._retry_easy_note(
                cid=cid,
                chunk_raw=chunk_raw,
                note_guidance=note_guidance,
                style_data=style_data,
                ctx_chunk=ctx_chunk,
            )
        samp = self._effective_sampler()
        seed = self.profile.get("seed")
        req_terms, opt_terms, _dropped = select_t_terms(
            chunk_raw, glossary_context_to_dict(ctx_chunk)
        )
        msgs = render_note_repair(
            chunk_raw, note_guidance, tuple(req_terms + opt_terms), style_data
        )
        return self._call_local_with_crash_breaker(
            lambda m=msgs: self.llama_runner._chat_complete(  # noqa: SLF001
                m,
                max_tokens=MAX_OUTPUT_TOKENS,
                temperature=samp["temperature"],
                top_p=samp["top_p"],
                top_k=samp["top_k"],
                min_p=samp["min_p"],
                repeat_penalty=samp.get("repeat_penalty"),
                seed=seed,
                cache_prompt=True,
                logit_bias=self.llama_runner._ensure_cjk_logit_bias(),  # noqa: SLF001
            )
        )

    # --- D / L / H0 capture hooks ---

    def _on_easy_span_draft(
        self,
        *,
        cid: int,
        span_idx: int,
        span: tuple[int, int],
        text: str,
        prev_span_repaired: bool,
    ) -> None:
        stage = "D_mixed_tail" if prev_span_repaired else "D"
        self._emit(
            "draft",
            {
                "chapter_id": cid,
                "span_idx": span_idx,
                "span": list(span),
                "stage": stage,
                "mixed_tail": bool(prev_span_repaired),
                "sha256": _sha256_text(text),
                "text": text,
            },
        )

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
        self._emit(
            "repair",
            {
                "chapter_id": cid,
                "span_idx": span_idx,
                "span": list(span),
                "kind": kind,
                "applied": bool(applied),
                "sha256": _sha256_text(text),
                "text": text,
            },
        )

    def _on_easy_chapter_promoted(
        self,
        *,
        cid: int,
        text: str,
        prom_hash: str,
        is_note: bool,
    ) -> None:
        self._last_promoted_hashes[int(cid)] = prom_hash
        stage = "L" if self.local_only else "H0"
        self._emit(
            "promoted",
            {
                "chapter_id": cid,
                "stage": stage,
                "is_note": bool(is_note),
                "sha256": prom_hash,
                "text": text,
            },
        )
