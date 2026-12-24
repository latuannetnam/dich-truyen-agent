from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any

import httpx
from pydantic import BaseModel, Field
import yaml

from dich_truyen_agent.glossary import validate_staged_glossary_consistency
from dich_truyen_agent.models import (
    BookState,
    ChapterCatalog,
    OperationStatus,
    QAFindingType,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.qa import run_qa_check
from dich_truyen_agent.storage import (
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
    sha256_file,
)
from dich_truyen_agent.text_norm import (
    CJK_IDEOGRAPH_RE,
    normalize_cjk_punctuation,
    normalize_staged_chapter_header,
)
from dich_truyen_agent.workspace import (
    next_translation_work_item,
    promote_chapter_translation,
    verify_staged_chapter,
)
from tools.clone_book_benchmark import clone_book_for_benchmark
from tools.local_benchmark.config import (
    DEFAULT_RUNS_ROOT,
    REPO_ROOT,
    BenchmarkConfig,
    ModelSpec,
)
from tools.local_benchmark.hardware import HardwareSampler
from tools.local_benchmark.lmstudio import (
    LMStudioClient,
    SubprocessRunner,
    list_local_models,
    load_model,
    match_local_model,
    unload_all_models,
    wait_for_model_ready,
)
from tools.local_benchmark.prompts import (
    build_general_novel_messages,
    build_hy_mt_messages,
    parse_general_novel_output,
    split_cjk_chunks,
    strip_thinking_blocks,
)


class ChapterBenchmarkRecord(BaseModel):
    """Per-chapter execution facts and gate outcomes."""

    chapter_id: int
    raw_cjk_chars: int = 0
    trans_chars: int = 0
    expansion_ratio: float = 0.0
    baseline_trans_chars: int = 0
    baseline_expansion_ratio: float = 0.0
    wall_seconds: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    decode_tok_per_s: float = 0.0
    stats_source: str = "unavailable"
    chunks_count: int = 1
    thinking_leaked: bool = False
    format_delimiter_missing: bool = False
    glossary_yaml_invalid: bool = False
    cjk_residue_count: int = 0
    glossary_conflict_count: int = 0
    attempt_1_passed: bool = False
    escalated_fallback: bool = False
    failure_buckets: list[str] = Field(default_factory=list)
    error_detail: str | None = None
    vram_baseline_mb: float | None = None
    vram_peak_mb: float | None = None
    gpu_util_avg_pct: float | None = None
    gpu_temp_peak_c: float | None = None
    ram_peak_gb: float | None = None
    output_path: str | None = None
    failed_draft_path: str | None = None


class ModelBenchmarkResult(BaseModel):
    """Aggregated benchmark result saved to benchmark-result.json for one model."""

    run_id: str
    model_key: str
    display_name: str
    lms_model_id: str
    adapter: str
    status: str  # "running" | "completed" | "skipped_missing" | "load_failed"
    started_at: str
    ended_at: str | None = None
    notes: str = ""
    chapters: list[ChapterBenchmarkRecord] = Field(default_factory=list)
    total_chapters: int = 0
    attempt_1_pass_count: int = 0
    attempt_1_pass_rate: float = 0.0
    estimated_agy_quota_savings_pct: float = 0.0
    avg_wall_seconds: float = 0.0
    est_minutes_per_100ch: float = 0.0
    avg_decode_tok_per_s: float = 0.0
    cjk_residue_total: int = 0
    glossary_conflict_count: int = 0
    thinking_leaked_count: int = 0
    avg_expansion_ratio: float = 0.0
    avg_baseline_expansion_ratio: float = 0.0
    new_glossary_terms_accepted: int | None = None
    archaic_modern_pronoun_warnings: int = 0
    curly_quote_warnings: int = 0
    terminal_punct_warnings: int = 0
    vram_baseline_mb: float | None = None
    vram_peak_mb: float | None = None
    gpu_temp_peak_c: float | None = None
    ram_peak_gb: float | None = None
    local_qa_findings: list[dict[str, Any]] = Field(default_factory=list)


def _resolve_source_book(source_book: str) -> Path:
    path = Path(source_book)
    if path.is_absolute():
        return path.resolve()
    return (REPO_ROOT / path).resolve()


def _count_glossary_terms(glossary_path: Path) -> int:
    if not glossary_path.is_file():
        return 0
    data = yaml.safe_load(glossary_path.read_text(encoding="utf-8")) or {}
    terms = data.get("terms") if isinstance(data, dict) else {}
    return len(terms) if isinstance(terms, dict) else 0


def _extract_glossary_pairs(glossary_context_text: str) -> list[tuple[str, str]]:
    if not glossary_context_text.strip():
        return []
    data = yaml.safe_load(glossary_context_text) or {}
    terms = data.get("terms") if isinstance(data, dict) else {}
    pairs: list[tuple[str, str]] = []
    if isinstance(terms, dict):
        for src, info in terms.items():
            if isinstance(info, dict) and isinstance(info.get("translation"), str):
                pairs.append((str(src), info["translation"].strip()))
    return pairs


def _write_result_json(path: Path, result: ModelBenchmarkResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        path,
        json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False),
    )


def _seed_baseline_fallback_chapter(
    ws_root: Path,
    source_book_dir: Path,
    chapter_id: int,
) -> Path:
    """Copy the agy baseline translation for `chapter_id` and seal state.yaml."""
    catalog = load_yaml_model(ws_root / "chapters.yaml", ChapterCatalog)
    entry = next((ch for ch in catalog.chapters if ch.chapter_id == chapter_id), None)
    if entry is None:
        raise ValueError(f"Chapter {chapter_id} missing from catalog in {ws_root}")

    src_trans = source_book_dir / "translations" / entry.translation_filename
    if not src_trans.is_file():
        raise FileNotFoundError(
            f"Baseline agy translation missing for fallback seeding: {src_trans}"
        )

    dst_trans = ws_root / "translations" / entry.translation_filename
    dst_trans.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_trans, dst_trans)
    digest = sha256_file(dst_trans)

    state_path = ws_root / "state.yaml"
    state = load_yaml_model(state_path, BookState)
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    for ch_state in state.chapters:
        if ch_state.chapter_id == chapter_id:
            ch_state.translation = StageRecord(
                status=StageStatus.COMPLETED,
                canonical_path=f"translations/{entry.translation_filename}",
                sha256=digest,
                updated_at=now_iso,
                error=None,
            )
            break
    atomic_write_yaml(state_path, state)
    return dst_trans


def _classify_verify_bucket(verify_data: dict[str, Any]) -> str:
    err_kind = str(verify_data.get("error_kind") or "verify_failed")
    if (
        err_kind in {"cjk_residue", "chinese_residue"}
        or int(verify_data.get("cjk_char_count") or 0) > 0
    ):
        return "cjk_residue"
    if err_kind == "bad_header":
        return "bad_header"
    if verify_data.get("length_ratio_ok") is False or err_kind == "length_ratio":
        return "length_ratio"
    return err_kind


def _summarize_model_result(
    result: ModelBenchmarkResult,
    *,
    ws_root: Path,
    glossary_before: int,
) -> None:
    chapters = result.chapters
    total = len(chapters)
    passed = sum(1 for c in chapters if c.attempt_1_passed)
    result.total_chapters = total
    result.attempt_1_pass_count = passed
    result.attempt_1_pass_rate = round(passed / total, 4) if total else 0.0
    result.estimated_agy_quota_savings_pct = round(
        result.attempt_1_pass_rate * 100.0, 1
    )

    if chapters:
        result.avg_wall_seconds = round(
            sum(c.wall_seconds for c in chapters) / total, 2
        )
        result.est_minutes_per_100ch = round(result.avg_wall_seconds * 100.0 / 60.0, 1)
        tps_vals = [c.decode_tok_per_s for c in chapters if c.decode_tok_per_s > 0]
        result.avg_decode_tok_per_s = (
            round(sum(tps_vals) / len(tps_vals), 2) if tps_vals else 0.0
        )
        result.cjk_residue_total = sum(c.cjk_residue_count for c in chapters)
        result.glossary_conflict_count = sum(
            c.glossary_conflict_count for c in chapters
        )
        result.thinking_leaked_count = sum(1 for c in chapters if c.thinking_leaked)
        result.avg_expansion_ratio = round(
            sum(c.expansion_ratio for c in chapters) / total, 2
        )
        result.avg_baseline_expansion_ratio = round(
            sum(c.baseline_expansion_ratio for c in chapters) / total, 2
        )
        vram_base = [
            c.vram_baseline_mb for c in chapters if c.vram_baseline_mb is not None
        ]
        vram_peaks = [c.vram_peak_mb for c in chapters if c.vram_peak_mb is not None]
        temps = [c.gpu_temp_peak_c for c in chapters if c.gpu_temp_peak_c is not None]
        rams = [c.ram_peak_gb for c in chapters if c.ram_peak_gb is not None]
        result.vram_baseline_mb = vram_base[0] if vram_base else None
        result.vram_peak_mb = max(vram_peaks) if vram_peaks else None
        result.gpu_temp_peak_c = max(temps) if temps else None
        result.ram_peak_gb = max(rams) if rams else None

    if result.adapter == "hy_mt_terminology":
        result.new_glossary_terms_accepted = None
    else:
        glossary_after = _count_glossary_terms(ws_root / "glossary.yaml")
        result.new_glossary_terms_accepted = max(0, glossary_after - glossary_before)

    local_chapter_ids = {c.chapter_id for c in chapters if c.attempt_1_passed}
    qa_report = run_qa_check(ws_root)
    pronoun_warn = 0
    curly_warn = 0
    punct_warn = 0
    local_findings: list[dict[str, Any]] = []
    for finding in qa_report.findings:
        if finding.chapter_id not in local_chapter_ids:
            continue
        msg_low = finding.message.lower()
        local_findings.append(finding.model_dump(mode="json"))
        if finding.finding_type is QAFindingType.STYLE and (
            "pronoun" in msg_low or "đại từ" in msg_low
        ):
            pronoun_warn += 1
        elif finding.finding_type is QAFindingType.STRUCTURAL and (
            "curly" in msg_low or "ngoặc kép cong" in msg_low
        ):
            curly_warn += 1
        elif finding.finding_type is QAFindingType.STRUCTURAL and (
            "missing terminal punctuation" in msg_low or "dấu câu kết" in msg_low
        ):
            punct_warn += 1
    result.archaic_modern_pronoun_warnings = pronoun_warn
    result.curly_quote_warnings = curly_warn
    result.terminal_punct_warnings = punct_warn
    result.local_qa_findings = local_findings


def run_model_benchmark(
    *,
    config: BenchmarkConfig,
    model_spec: ModelSpec,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    client: LMStudioClient,
    model_identifier: str,
    sampler_factory: Callable[[], HardwareSampler] = HardwareSampler,
) -> ModelBenchmarkResult:
    """Clone isolated workspace and run sequential Attempt-1 benchmark for one model."""
    source_book_dir = _resolve_source_book(config.source_book)
    model_dir = runs_root / run_id / model_spec.key
    ws_root = model_dir / "workspace"
    failed_dir = model_dir / "failed_drafts"
    result_path = model_dir / "benchmark-result.json"

    clone_book_for_benchmark(
        source_dir=source_book_dir,
        target_dir=ws_root,
        new_slug=f"{model_spec.key}-bench",
        reset_glossary=False,
        start_chapter=config.start_chapter,
        end_chapter=config.end_chapter,
    )
    glossary_before = _count_glossary_terms(ws_root / "glossary.yaml")
    catalog = load_yaml_model(ws_root / "chapters.yaml", ChapterCatalog)
    catalog_by_id = {ch.chapter_id: ch for ch in catalog.chapters}

    result = ModelBenchmarkResult(
        run_id=run_id,
        model_key=model_spec.key,
        display_name=model_spec.display_name,
        lms_model_id=model_spec.lms_model_id,
        adapter=model_spec.adapter,
        status="running",
        started_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        notes=model_spec.notes,
    )
    _write_result_json(result_path, result)

    for chapter_id in range(config.start_chapter, config.end_chapter + 1):
        work_item = next_translation_work_item(ws_root, include_glossary_context=True)
        if work_item.status is not OperationStatus.OK:
            raise RuntimeError(
                f"Failed to prepare work item for chapter {chapter_id}: {work_item.reason}"
            )
        payload = work_item.data
        raw_path = Path(payload["raw_path"])
        style_path = Path(payload["style_path"])
        gctx_path = (
            Path(payload["glossary_context_path"])
            if payload.get("glossary_context_path")
            else None
        )
        prev_tail_path = (
            Path(payload["prev_tail_path"]) if payload.get("prev_tail_path") else None
        )
        staged_txt = Path(payload["staged_txt"])
        staged_yaml = Path(payload["staged_yaml"])

        raw_text = raw_path.read_text(encoding="utf-8")
        raw_cjk_chars = len(CJK_IDEOGRAPH_RE.findall(raw_text))
        style_data = yaml.safe_load(style_path.read_text(encoding="utf-8")) or {}
        gctx_text = (
            gctx_path.read_text(encoding="utf-8")
            if gctx_path and gctx_path.is_file()
            else ""
        )
        prev_tail_text = (
            prev_tail_path.read_text(encoding="utf-8")
            if prev_tail_path and prev_tail_path.is_file()
            else ""
        )

        entry = catalog_by_id[chapter_id]
        baseline_file = source_book_dir / "translations" / entry.translation_filename
        baseline_chars = (
            len(baseline_file.read_text(encoding="utf-8"))
            if baseline_file.is_file()
            else 0
        )

        record = ChapterBenchmarkRecord(
            chapter_id=chapter_id,
            raw_cjk_chars=raw_cjk_chars,
            baseline_trans_chars=baseline_chars,
            baseline_expansion_ratio=round(baseline_chars / max(raw_cjk_chars, 1), 2),
        )

        started = time.perf_counter()
        sampler_ref: HardwareSampler | None = None
        inference_ok = False
        trans_text = ""
        proposals: dict[str, Any] = {}
        try:
            with sampler_factory() as sampler:
                sampler_ref = sampler
                if model_spec.adapter == "hy_mt_terminology":
                    glossary_pairs = _extract_glossary_pairs(gctx_text)
                    chunks = split_cjk_chunks(
                        raw_text, max_cjk=model_spec.chunk_max_cjk or 2500
                    )
                    record.chunks_count = len(chunks)
                    translated_chunks: list[str] = []
                    total_wall = 0.0
                    total_prompt_tok = 0
                    total_comp_tok = 0
                    tps_samples: list[float] = []
                    last_context = prev_tail_text[-800:]
                    for idx, chunk in enumerate(chunks):
                        messages = build_hy_mt_messages(
                            glossary_pairs=glossary_pairs,
                            context_snippet=last_context,
                            source_text=chunk,
                            include_header_hint=(idx == 0),
                            chapter_id=chapter_id,
                        )
                        resp = client.chat_completion(
                            model=model_identifier,
                            messages=messages,
                            temperature=model_spec.temperature,
                            top_p=model_spec.top_p,
                            max_tokens=model_spec.max_tokens,
                            extra_body=model_spec.extra_body,
                        )
                        cleaned_chunk, leaked = strip_thinking_blocks(resp.content)
                        record.thinking_leaked = record.thinking_leaked or leaked
                        translated_chunks.append(cleaned_chunk)
                        last_context = cleaned_chunk[-400:]
                        total_wall += resp.wall_seconds
                        total_prompt_tok += resp.prompt_tokens
                        total_comp_tok += resp.completion_tokens
                        if resp.decode_tok_per_s > 0:
                            tps_samples.append(resp.decode_tok_per_s)
                        record.wall_seconds = round(total_wall, 3)
                        record.prompt_tokens = total_prompt_tok
                        record.completion_tokens = total_comp_tok
                        record.decode_tok_per_s = (
                            round(sum(tps_samples) / len(tps_samples), 2)
                            if tps_samples
                            else 0.0
                        )
                        record.stats_source = resp.stats_source
                    trans_text = "\n\n".join(translated_chunks)
                else:
                    messages = build_general_novel_messages(
                        chapter_id=chapter_id,
                        style_data=style_data,
                        glossary_context_text=gctx_text,
                        prev_tail_text=prev_tail_text,
                        raw_text=raw_text,
                    )
                    resp = client.chat_completion(
                        model=model_identifier,
                        messages=messages,
                        temperature=model_spec.temperature,
                        top_p=model_spec.top_p,
                        max_tokens=model_spec.max_tokens,
                        extra_body=model_spec.extra_body,
                    )
                    parsed = parse_general_novel_output(
                        resp.content, chapter_id=chapter_id
                    )
                    trans_text = parsed.translation_text
                    proposals = parsed.proposals
                    record.thinking_leaked = parsed.thinking_leaked
                    record.format_delimiter_missing = parsed.format_delimiter_missing
                    record.glossary_yaml_invalid = parsed.glossary_yaml_invalid
                    record.wall_seconds = resp.wall_seconds
                    record.prompt_tokens = resp.prompt_tokens
                    record.completion_tokens = resp.completion_tokens
                    record.decode_tok_per_s = resp.decode_tok_per_s
                    record.stats_source = resp.stats_source
            inference_ok = True
        except httpx.TimeoutException as exc:
            record.escalated_fallback = True
            record.failure_buckets = ["timeout"]
            record.error_detail = str(exc)
        except Exception as exc:
            record.escalated_fallback = True
            record.failure_buckets = ["runtime_error"]
            record.error_detail = f"{type(exc).__name__}: {exc}"
        finally:
            elapsed = round(time.perf_counter() - started, 3)
            if not inference_ok:
                record.wall_seconds = round(max(record.wall_seconds, elapsed), 3)
            elif record.wall_seconds <= 0.0:
                record.wall_seconds = elapsed
            if sampler_ref is not None:
                hw = sampler_ref.metrics
                record.vram_baseline_mb = hw.vram_baseline_mb
                record.vram_peak_mb = hw.vram_peak_mb
                record.gpu_util_avg_pct = hw.gpu_util_avg_pct
                record.gpu_temp_peak_c = hw.gpu_temp_peak_c
                record.ram_peak_gb = hw.ram_peak_gb

        if not inference_ok:
            _seed_baseline_fallback_chapter(ws_root, source_book_dir, chapter_id)
        else:
            normalized = normalize_staged_chapter_header(
                normalize_cjk_punctuation(trans_text), chapter_id
            )
            record.trans_chars = len(normalized)
            record.expansion_ratio = round(
                record.trans_chars / max(raw_cjk_chars, 1), 2
            )
            record.cjk_residue_count = len(CJK_IDEOGRAPH_RE.findall(normalized))

            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(staged_txt, normalized)
            staged_yaml_arg: Path | None = None
            if proposals:
                yaml_payload = {
                    term: info.model_dump(exclude_none=True)
                    for term, info in proposals.items()
                }
                atomic_write_text(
                    staged_yaml,
                    yaml.safe_dump(yaml_payload, allow_unicode=True, sort_keys=False),
                )
                staged_yaml_arg = staged_yaml

            verify_res = verify_staged_chapter(
                ws_root, chapter_id, staged_txt_path=staged_txt
            )
            glossary_res = validate_staged_glossary_consistency(
                ws_root, chapter_id, proposals, normalized, raw_path
            )

            buckets: list[str] = []
            reasons: list[str] = []
            if verify_res.status is not OperationStatus.OK:
                buckets.append(_classify_verify_bucket(verify_res.data or {}))
                reasons.append(verify_res.reason)
            if glossary_res.status is not OperationStatus.OK:
                g_data = glossary_res.data or {}
                conflict_count = len(g_data.get("proposal_conflicts") or []) + len(
                    g_data.get("rejected_alias_usages") or []
                )
                record.glossary_conflict_count = conflict_count
                buckets.append(str(g_data.get("error_kind") or "glossary_conflict"))
                reasons.append(glossary_res.reason)

            if not buckets:
                promote_res = promote_chapter_translation(
                    ws_root,
                    chapter_id,
                    staged_txt_path=staged_txt,
                    staged_yaml_path=staged_yaml_arg,
                )
                if promote_res.status is OperationStatus.OK:
                    record.attempt_1_passed = True
                    record.output_path = str(
                        (
                            ws_root / "translations" / entry.translation_filename
                        ).resolve()
                    )
                else:
                    buckets.append("promote_failed")
                    reasons.append(promote_res.reason)

            if not record.attempt_1_passed:
                record.escalated_fallback = True
                record.failure_buckets = buckets
                record.error_detail = " | ".join(reasons)
                failed_dir.mkdir(parents=True, exist_ok=True)
                draft_path = failed_dir / f"ch{chapter_id}.txt"
                atomic_write_text(draft_path, normalized)
                record.failed_draft_path = str(draft_path.resolve())
                _seed_baseline_fallback_chapter(ws_root, source_book_dir, chapter_id)

        result.chapters.append(record)
        _write_result_json(result_path, result)

    _summarize_model_result(result, ws_root=ws_root, glossary_before=glossary_before)
    result.status = "completed"
    result.ended_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    _write_result_json(result_path, result)
    return result


def run_benchmark_suite(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    model_filter: list[str] | None = None,
    auto_load: bool = True,
    resume: bool = False,
    lms_runner: SubprocessRunner = subprocess.run,
    client_factory: Callable[[str], LMStudioClient] | None = None,
) -> list[ModelBenchmarkResult]:
    """Run benchmark across selected models with optional auto-load and resume."""
    selected = config.models
    if model_filter:
        wanted = set(model_filter)
        selected = [m for m in config.models if m.key in wanted]
        missing_keys = wanted - {m.key for m in selected}
        if missing_keys:
            raise ValueError(f"Unknown model key(s): {sorted(missing_keys)}")

    if not auto_load and len(selected) != 1:
        raise ValueError(
            "--no-auto-load requires selecting exactly 1 model via --models"
        )

    completed_by_key: dict[str, ModelBenchmarkResult] = {}
    pending_specs: list[ModelSpec] = []
    for spec in selected:
        result_path = runs_root / run_id / spec.key / "benchmark-result.json"
        if resume and result_path.is_file():
            existing = ModelBenchmarkResult.model_validate_json(
                result_path.read_text(encoding="utf-8")
            )
            if existing.status == "completed":
                completed_by_key[spec.key] = existing
                continue
        pending_specs.append(spec)

    if not pending_specs:
        return [completed_by_key[spec.key] for spec in selected]

    make_client = client_factory or (
        lambda url: LMStudioClient(url, timeout_seconds=config.request_timeout_seconds)
    )
    installed = list_local_models(runner=lms_runner) if auto_load else []
    results: list[ModelBenchmarkResult] = []
    loaded_any = False
    try:
        for spec in selected:
            if spec.key in completed_by_key:
                results.append(completed_by_key[spec.key])
                continue
            result_path = runs_root / run_id / spec.key / "benchmark-result.json"

            if auto_load:
                matched_id = match_local_model(spec.lms_model_id, installed)
                if matched_id is None:
                    skipped = ModelBenchmarkResult(
                        run_id=run_id,
                        model_key=spec.key,
                        display_name=spec.display_name,
                        lms_model_id=spec.lms_model_id,
                        adapter=spec.adapter,
                        status="skipped_missing",
                        started_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        ended_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        notes=f"Model '{spec.lms_model_id}' not found in `lms ls`.",
                    )
                    _write_result_json(result_path, skipped)
                    results.append(skipped)
                    continue

                loaded_any = True
                unload_all_models(runner=lms_runner)
                try:
                    load_model(
                        matched_id,
                        context_length=spec.context_length,
                        gpu_offload=spec.gpu_offload,
                        identifier=spec.key,
                        timeout=config.load_timeout_seconds,
                        runner=lms_runner,
                    )
                except Exception as exc:
                    failed = ModelBenchmarkResult(
                        run_id=run_id,
                        model_key=spec.key,
                        display_name=spec.display_name,
                        lms_model_id=spec.lms_model_id,
                        adapter=spec.adapter,
                        status="load_failed",
                        started_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        ended_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        notes=f"lms load failed: {exc}",
                    )
                    _write_result_json(result_path, failed)
                    results.append(failed)
                    continue

                with make_client(config.lm_studio_base_url) as client:
                    ready = wait_for_model_ready(
                        client,
                        spec.key,
                        timeout_seconds=config.load_timeout_seconds,
                    )
                    if not ready:
                        failed = ModelBenchmarkResult(
                            run_id=run_id,
                            model_key=spec.key,
                            display_name=spec.display_name,
                            lms_model_id=spec.lms_model_id,
                            adapter=spec.adapter,
                            status="load_failed",
                            started_at=datetime.now(UTC)
                            .isoformat()
                            .replace("+00:00", "Z"),
                            ended_at=datetime.now(UTC)
                            .isoformat()
                            .replace("+00:00", "Z"),
                            notes=f"Timed out waiting for '{spec.key}' at /v1/models.",
                        )
                        _write_result_json(result_path, failed)
                        results.append(failed)
                        continue
                    res = run_model_benchmark(
                        config=config,
                        model_spec=spec,
                        run_id=run_id,
                        runs_root=runs_root,
                        client=client,
                        model_identifier=spec.key,
                    )
                    results.append(res)
            else:
                with make_client(config.lm_studio_base_url) as client:
                    loaded = client.list_loaded_models()
                    if not loaded:
                        raise RuntimeError(
                            "No model is currently loaded in LM Studio for --no-auto-load."
                        )
                    active_id = spec.key if spec.key in loaded else loaded[0]
                    res = run_model_benchmark(
                        config=config,
                        model_spec=spec,
                        run_id=run_id,
                        runs_root=runs_root,
                        client=client,
                        model_identifier=active_id,
                    )
                    results.append(res)
    finally:
        if auto_load and loaded_any:
            unload_all_models(runner=lms_runner)
    return results
