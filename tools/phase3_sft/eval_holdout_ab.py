from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import ctypes
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dich_truyen_agent.glossary import (  # noqa: E402
    _rejected_aliases_by_term,
    build_chapter_glossary_context,
)
from dich_truyen_agent.models import (  # noqa: E402
    ChapterCatalog,
    GlossaryConflictReport,
)
from dich_truyen_agent.orchestrator.hybrid import (  # noqa: E402
    _apply_line_patches,
    _format_local_glossary_compact,
)
from dich_truyen_agent.orchestrator.hybrid_quality import (  # noqa: E402
    FOREIGN_EAST_ASIAN_RE,
    canonicalize_glossary_orthography,
    normalize_chunk_quotes,
    normalize_hybrid_chunk0_header,
    normalize_scene_dividers,
    split_chapter_into_semantic_chunks,
    strip_duplicate_continuation_header,
    verify_chunk_translation,
)
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner  # noqa: E402
from dich_truyen_agent.orchestrator.runners.llama_server import (  # noqa: E402
    LlamaServerManager,
    LlamaServerRunner,
    _extract_json_object,
)
from dich_truyen_agent.paths import workspace_paths  # noqa: E402
from dich_truyen_agent.storage import atomic_write_text, load_yaml_model  # noqa: E402
from dich_truyen_agent.text_norm import normalize_cjk_punctuation  # noqa: E402
from tools.local_benchmark.report import (  # noqa: E402
    RUBRIC_WEIGHTS,
    _extract_judge_scores,
    _prompt_file_ref,
    _validate_judge_scores,
    compute_weighted_score,
)
from tools.phase3_sft import DEFAULT_EVAL_DIR, PHASE3_SEED, REPO_ROOT  # noqa: E402
from tools.phase3_sft.glossary_slice import load_frozen_snapshot_glossary  # noqa: E402
from tools.phase3_sft.holdout import EVAL_SLICES  # noqa: E402

_APPS_MARKER = "---APPS---"
_BLIND_KEY_RE = re.compile(r"^(?P<book>.+):ch(?P<cid>\d+)$")
_ROLE_ORDER: tuple[str, ...] = ("base", "sft", "agy_reference")
DEFAULT_JUDGE_MODEL = "gemini-4-neon-medium"
DEFAULT_ACCEPTANCE_REPORT = (
    REPO_ROOT / "docs" / "benchmarks" / "phase3-sft-acceptance.md"
)


def build_baseline_cache_key(
    *, base_gguf_id: str, prompt_hash: str, snapshot_hashes: dict[str, str]
) -> str:
    """Compute deterministic SHA-256 cache key for Pure-Local Base v2.11.2 outputs."""
    payload = json.dumps(
        {
            "base_gguf_id": base_gguf_id,
            "prompt_hash": prompt_hash,
            "snapshot_hashes": dict(sorted(snapshot_hashes.items())),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def shuffle_three_way_labels(
    *, book: str, chapter_id: int, seed: int = PHASE3_SEED
) -> dict[str, str]:
    """Shuffle A/B/C labels deterministically and independently per chapter."""
    rng = random.Random(f"{seed}:{book}:{chapter_id}")
    candidates = list(_ROLE_ORDER)
    rng.shuffle(candidates)
    return {"A": candidates[0], "B": candidates[1], "C": candidates[2]}


def select_winning_checkpoint(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Select best checkpoint from quick dual-book screen."""
    if not candidates:
        raise ValueError("No checkpoint screen results provided")
    return sorted(
        candidates,
        key=lambda c: (
            int(c.get("hard_errors", 999)),
            int(c.get("would_escalate_chunks", 999)),
            -float(c.get("avg_decode_tok_s", 0.0)),
            -float(c.get("mtp_accept_pct", 0.0)),
        ),
    )[0]


def evaluate_phase3_gates(
    *,
    base_score: float,
    sft_score: float,
    agy_score: float,
    hard_errors: int,
    avg_decode_tok_s: float,
    base_would_escalate: int,
    sft_would_escalate: int,
    tier2_chapter_escalated: int | None = 0,
) -> dict[str, Any]:
    """Evaluate calibrated Step 3.2 Pass Gate and Phase-3-Close Gate."""
    delta_vs_base = round(sft_score - base_score, 2)
    gap_vs_agy = round(agy_score - sft_score, 2)
    base_metrics_ok = (
        hard_errors == 0
        and avg_decode_tok_s >= 65.0
        and sft_would_escalate < base_would_escalate
        and delta_vs_base >= 1.00
    )
    if tier2_chapter_escalated is None:
        pass_gate = False
        close_phase3 = False
        next_action = "RUN_TIER2_SMOKE" if base_metrics_ok else "ITERATE_SFT"
    else:
        pass_gate = base_metrics_ok and tier2_chapter_escalated == 0
        close_phase3 = pass_gate and (gap_vs_agy <= 1.00 or sft_score >= 8.00)
        next_action = (
            "CLOSE_PHASE3"
            if close_phase3
            else ("OPEN_STEP_33_DPO" if pass_gate else "ITERATE_SFT")
        )
    return {
        "pass_gate": pass_gate,
        "close_phase3": close_phase3,
        "delta_vs_base": delta_vs_base,
        "gap_vs_agy": gap_vs_agy,
        "tier2_chapter_escalated": tier2_chapter_escalated,
        "next_action": next_action,
    }


def _default_nvidia_smi_runner() -> tuple[int, str]:
    try:
        mem_proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.free,memory.total",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        return 127, str(exc)
    if mem_proc.returncode != 0:
        err = (mem_proc.stderr or mem_proc.stdout or "").strip()
        return mem_proc.returncode, err
    try:
        apps_proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,process_name,used_memory",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        apps_out = apps_proc.stdout.strip() if apps_proc.returncode == 0 else ""
    except OSError:
        apps_out = ""
    combined = mem_proc.stdout.strip()
    if apps_out:
        combined = f"{combined}\n{_APPS_MARKER}\n{apps_out}"
    return 0, combined


def _detect_available_ram_gib() -> float | None:
    """Return available physical host RAM in GiB, or None if unavailable."""
    try:
        if os.name == "nt":

            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return float(status.ullAvailPhys) / (1024**3)
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            for line in meminfo.read_text(
                encoding="utf-8", errors="ignore"
            ).splitlines():
                if line.startswith("MemAvailable:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return float(parts[1]) / (1024**2)
    except Exception:
        return None
    return None


def _detect_free_disk_gib(path: Path) -> float:
    probe = Path(path).resolve()
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return float(shutil.disk_usage(probe).free) / (1024**3)


def _parse_int_or_none(value: str) -> int | None:
    cleaned = value.strip()
    if not cleaned or cleaned.upper() in {"N/A", "[N/A]", "[NOT SUPPORTED]"}:
        return None
    try:
        return int(float(cleaned))
    except ValueError:
        return None


def _parse_nvidia_smi_output(
    raw_output: str,
) -> tuple[int | None, int | None, list[dict[str, Any]]]:
    if _APPS_MARKER in raw_output:
        mem_part, apps_part = raw_output.split(_APPS_MARKER, 1)
    else:
        mem_part, apps_part = raw_output, ""

    gpu_entries: list[tuple[int, int | None]] = []
    gpu_processes: list[dict[str, Any]] = []

    for line in mem_part.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        cols = [c.strip() for c in stripped.split(",")]
        if len(cols) == 2:
            free_val = _parse_int_or_none(cols[0])
            total_val = _parse_int_or_none(cols[1])
            if free_val is not None:
                gpu_entries.append((free_val, total_val))
        elif len(cols) >= 3 and _APPS_MARKER not in raw_output:
            gpu_processes.append(
                {
                    "pid": _parse_int_or_none(cols[0]) or cols[0],
                    "process_name": ",".join(cols[1:-1]).strip(),
                    "used_memory_mib": _parse_int_or_none(cols[-1]),
                }
            )

    for line in apps_part.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        cols = [c.strip() for c in stripped.split(",")]
        if len(cols) >= 3:
            gpu_processes.append(
                {
                    "pid": _parse_int_or_none(cols[0]) or cols[0],
                    "process_name": ",".join(cols[1:-1]).strip(),
                    "used_memory_mib": _parse_int_or_none(cols[-1]),
                }
            )

    if not gpu_entries:
        return None, None, gpu_processes
    best_free, best_total = max(gpu_entries, key=lambda pair: pair[0])
    return best_free, best_total, gpu_processes


def check_local_gpu_resources(
    *,
    min_free_vram_mib: int = 10000,
    min_free_ram_gib: float = 20.0,
    min_free_disk_gib: float = 10.0,
    check_path: Path = REPO_ROOT,
    nvidia_smi_runner: Callable[[], tuple[int, str]] | None = None,
    ram_avail_gib_fn: Callable[[], float | None] | None = None,
    disk_free_gib_fn: Callable[[Path], float] | None = None,
) -> dict[str, Any]:
    """Check free GPU VRAM, available host RAM, free disk, and active GPU processes."""
    smi_fn = nvidia_smi_runner or _default_nvidia_smi_runner
    ram_fn = ram_avail_gib_fn or _detect_available_ram_gib
    disk_fn = disk_free_gib_fn or _detect_free_disk_gib

    reasons: list[str] = []
    rc, smi_out = smi_fn()
    free_vram_mib: int | None = None
    total_vram_mib: int | None = None
    gpu_processes: list[dict[str, Any]] = []
    if rc != 0:
        detail = smi_out.strip() or f"exit code {rc}"
        reasons.append(f"nvidia-smi failed (exit {rc}): {detail}")
    else:
        free_vram_mib, total_vram_mib, gpu_processes = _parse_nvidia_smi_output(smi_out)
        if free_vram_mib is None:
            reasons.append("unable to parse free VRAM from nvidia-smi output")
        elif free_vram_mib < min_free_vram_mib:
            reasons.append(f"free VRAM {free_vram_mib} MiB < {min_free_vram_mib} MiB")

    free_ram_gib = ram_fn()
    if free_ram_gib is None:
        reasons.append("unable to determine available host RAM")
    elif free_ram_gib < min_free_ram_gib:
        reasons.append(
            f"available RAM {free_ram_gib:.1f} GiB < {min_free_ram_gib:.1f} GiB"
        )

    free_disk_gib = float(disk_fn(check_path))
    if free_disk_gib < min_free_disk_gib:
        reasons.append(
            f"free disk {free_disk_gib:.1f} GiB < {min_free_disk_gib:.1f} GiB"
        )

    return {
        "ok": not reasons,
        "free_vram_mib": free_vram_mib,
        "total_vram_mib": total_vram_mib,
        "free_ram_gib": round(free_ram_gib, 2) if free_ram_gib is not None else None,
        "free_disk_gib": round(free_disk_gib, 2),
        "gpu_processes": gpu_processes,
        "reasons": reasons,
    }


def _print_resource_guard_failure(status: dict[str, Any]) -> None:
    lines = [
        "Local GPU pre-flight resource check failed (aborting without starting llama-server):",
        f"  free VRAM: {status.get('free_vram_mib')} MiB (total: {status.get('total_vram_mib')} MiB)",
        f"  available RAM: {status.get('free_ram_gib')} GiB",
        f"  free disk: {status.get('free_disk_gib')} GiB",
    ]
    procs = status.get("gpu_processes") or []
    if procs:
        lines.append("  active GPU compute processes:")
        for proc in procs:
            lines.append(
                f"    - pid={proc.get('pid')} name={proc.get('process_name')} "
                f"used_mib={proc.get('used_memory_mib')}"
            )
    else:
        lines.append("  active GPU compute processes: none")
    for reason in status.get("reasons") or []:
        lines.append(f"  reason: {reason}")
    lines.append("  pass --skip-resource-check to override explicitly.")
    print("\n".join(lines), file=sys.stderr)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _compute_eval_prompt_hash(repo_root: Path = REPO_ROOT) -> str:
    """Hash prompt/postprocessing sources so stale Base cache entries invalidate on edits."""
    digest = hashlib.sha256()
    for rel in (
        Path("src/dich_truyen_agent/orchestrator/runners/llama_server.py"),
        Path("tools/phase3_sft/eval_holdout_ab.py"),
    ):
        digest.update(rel.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update((repo_root / rel).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def _default_user_home() -> Path:
    user_profile = os.environ.get("USERPROFILE")
    if user_profile:
        return Path(user_profile)
    return Path.home()


def _sanitize_for_markdown(text: str) -> str:
    """Replace repo root and local home directory prefixes case-insensitively."""
    replacements: list[tuple[str, str]] = []
    for root_candidate in {str(REPO_ROOT), str(REPO_ROOT.resolve())}:
        if len(root_candidate) >= 4:
            replacements.append((root_candidate, "$PWD"))
            replacements.append((root_candidate.replace("\\", "/"), "$PWD"))
    for env_key, placeholder in (("USERPROFILE", "%USERPROFILE%"), ("HOME", "$HOME")):
        raw_val = (os.environ.get(env_key) or "").strip()
        if not raw_val or len(raw_val) < 4:
            continue
        replacements.append((raw_val, placeholder))
        replacements.append((raw_val.replace("\\", "/"), placeholder))
    sanitized = text
    for target, placeholder in sorted(
        set(replacements), key=lambda pair: len(pair[0]), reverse=True
    ):
        sanitized = re.sub(
            re.escape(target),
            lambda _m, rep=placeholder: rep,
            sanitized,
            flags=re.IGNORECASE,
        )
    return sanitized


def _postprocess_chunk_text(
    text: str,
    *,
    chapter_id: int,
    is_continuation: bool,
    ctx: Any,
    raw_text: str = "",
) -> str:
    """Match HybridTranslationPipeline._postprocess_chunk_text step order."""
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


def _load_snapshot_glossary_and_aliases(
    book_dir: Path, snap_path: Path
) -> tuple[Any, dict[str, list[str]]]:
    paths = workspace_paths(book_dir.parent, book_dir.name)
    glossary, _ = load_frozen_snapshot_glossary(snap_path)
    conflict_report = (
        load_yaml_model(paths.glossary_conflicts, GlossaryConflictReport)
        if paths.glossary_conflicts.is_file()
        else GlossaryConflictReport(conflicts=[])
    )
    aliases = _rejected_aliases_by_term(glossary, conflict_report)
    return glossary, aliases


def _run_pure_local_slice(
    *,
    books_dir: Path,
    slices: Sequence[dict[str, Any]],
    out_dir: Path,
    base_gguf: Path,
    mtp_gguf: Path | None,
    lora_gguf: Path | None,
    port: int,
    llama_bin: Path | None = None,
) -> dict[str, Any]:
    effective_llama_bin = llama_bin or (
        _default_user_home() / ".local" / "llama-server" / "bin" / "llama-server.exe"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "llama_server.log"
    mgr = LlamaServerManager(
        base_url=f"http://127.0.0.1:{port}",
        llama_bin=str(effective_llama_bin),
        llama_model=str(base_gguf),
        llama_mtp_model=str(mtp_gguf) if mtp_gguf else None,
        llama_lora=str(lora_gguf) if lora_gguf else None,
        ctx_size=16384,
        n_cpu_moe=None,
        log_path=log_path,
    )
    runner = LlamaServerRunner(
        base_url=f"http://127.0.0.1:{port}",
        ctx_size=16384,
        llama_model=str(base_gguf),
    )

    chapter_results: list[dict[str, Any]] = []
    decode_samples: list[float] = []
    draft_total = 0
    draft_accepted = 0
    hard_errors = 0
    repair_json_errors = 0
    would_escalate_chunks = 0

    with mgr:
        for sl in slices:
            book_dir = books_dir / sl["book"]
            catalog = load_yaml_model(book_dir / "chapters.yaml", ChapterCatalog)
            by_id = {ch.chapter_id: ch for ch in catalog.chapters}
            style_data = (
                yaml.safe_load((book_dir / "style.yaml").read_text(encoding="utf-8"))
                if (book_dir / "style.yaml").is_file()
                else {"name": "tien_hiep", "tone": "archaic"}
            ) or {"name": "tien_hiep", "tone": "archaic"}
            style_tone = str(style_data.get("tone") or "")
            snap_path = book_dir / "checkpoints" / "glossary-snapshots" / sl["snapshot"]
            glossary, aliases = _load_snapshot_glossary_and_aliases(book_dir, snap_path)
            for cid in sl["chapters"]:
                ch = by_id[cid]
                raw_text = (book_dir / "raw" / ch.raw_filename).read_text(
                    encoding="utf-8"
                )
                chunks = split_chapter_into_semantic_chunks(raw_text, target_cjk=3500)
                chapter_ctx = build_chapter_glossary_context(
                    book_dir,
                    cid,
                    raw_text,
                    glossary=glossary,
                    rejected_aliases=aliases,
                )
                chapter_compact = _format_local_glossary_compact(chapter_ctx)
                prev_tail = ""
                translated_parts: list[str] = []
                ch_would_esc = 0
                ch_hard_err = 0
                ch_repair_json_err = 0
                for idx, raw_chunk in enumerate(chunks):
                    ctx = build_chapter_glossary_context(
                        book_dir,
                        cid,
                        raw_chunk,
                        glossary=glossary,
                        rejected_aliases=aliases,
                    )
                    ctx_compact = _format_local_glossary_compact(ctx)
                    res = runner.translate_text(
                        chapter_id=cid,
                        style_data=style_data,
                        glossary_context_text=ctx_compact,
                        system_glossary_context_text=chapter_compact,
                        prev_tail_text=prev_tail,
                        raw_text=raw_chunk,
                        is_continuation=idx > 0,
                    )
                    if res.decode_tok_per_s > 0.0:
                        decode_samples.append(res.decode_tok_per_s)
                    draft_total += res.draft_total
                    draft_accepted += res.draft_accepted
                    vi_chunk = _postprocess_chunk_text(
                        res.content,
                        chapter_id=cid,
                        is_continuation=idx > 0,
                        ctx=ctx,
                        raw_text=raw_chunk,
                    )
                    ver = verify_chunk_translation(
                        raw_chunk,
                        vi_chunk,
                        ctx,
                        is_continuation=idx > 0,
                        style_tone=style_tone,
                        chapter_id=cid,
                    )
                    if not ver.ok and (ver.bad_lines or ver.missing_terms):
                        try:
                            patches, rep_res = runner.repair_lines(
                                chapter_id=cid,
                                bad_lines=ver.bad_lines[:15],
                                glossary_context_text=ctx_compact,
                                style_data=style_data,
                                missing_terms=ver.missing_terms or None,
                                translated_lines=vi_chunk.splitlines(),
                                raw_text=raw_chunk,
                            )
                            if rep_res.decode_tok_per_s > 0.0:
                                decode_samples.append(rep_res.decode_tok_per_s)
                            draft_total += rep_res.draft_total
                            draft_accepted += rep_res.draft_accepted
                            rep_obj = _extract_json_object(rep_res.content)
                            if rep_obj is None or not isinstance(
                                rep_obj.get("patches"), list
                            ):
                                ch_hard_err += 1
                                ch_repair_json_err += 1
                            vi_chunk = _apply_line_patches(vi_chunk, patches)
                            vi_chunk = _postprocess_chunk_text(
                                vi_chunk,
                                chapter_id=cid,
                                is_continuation=idx > 0,
                                ctx=ctx,
                                raw_text=raw_chunk,
                            )
                        except Exception:
                            ch_hard_err += 1
                    ver_after = verify_chunk_translation(
                        raw_chunk,
                        vi_chunk,
                        ctx,
                        is_continuation=idx > 0,
                        style_tone=style_tone,
                        chapter_id=cid,
                    )
                    if (
                        FOREIGN_EAST_ASIAN_RE.search(vi_chunk)
                        or ver_after.dropped_content
                    ):
                        ch_hard_err += 1
                    if not ver_after.ok:
                        ch_would_esc += 1
                    translated_parts.append(vi_chunk.strip())
                    prev_tail = vi_chunk[-1500:]
                full_vi = "\n\n".join(translated_parts)
                tr_out = out_dir / f"{sl['book']}-ch{cid:04d}.txt"
                atomic_write_text(tr_out, full_vi + "\n")
                hard_errors += ch_hard_err
                repair_json_errors += ch_repair_json_err
                would_escalate_chunks += ch_would_esc
                chapter_results.append(
                    {
                        "book": sl["book"],
                        "chapter_id": cid,
                        "chunks": len(chunks),
                        "hard_errors": ch_hard_err,
                        "would_escalate_chunks": ch_would_esc,
                        "translation_path": str(tr_out),
                    }
                )

    avg_decode = round(sum(decode_samples) / max(1, len(decode_samples)), 2)
    mtp_pct = (
        round(100.0 * draft_accepted / max(1, draft_total), 2) if draft_total else 0.0
    )
    summary = {
        "hard_errors": hard_errors,
        "repair_json_errors": repair_json_errors,
        "would_escalate_chunks": would_escalate_chunks,
        "avg_decode_tok_s": avg_decode,
        "mtp_accept_pct": mtp_pct,
        "chapters": chapter_results,
    }
    atomic_write_text(
        out_dir / "summary.json",
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
    )
    return summary


def _parse_blind_key_entry(key: str) -> tuple[str, int]:
    match = _BLIND_KEY_RE.match(key.strip())
    if match is None:
        raise ValueError(f"Invalid blind key entry {key!r}; expected '<book>:ch<id>'")
    return match.group("book"), int(match.group("cid"))


def _resolve_default_base_dir(base_dir: Path | None) -> Path:
    if base_dir is not None:
        return base_dir
    cache_root = DEFAULT_EVAL_DIR / "baseline_cache"
    if not cache_root.is_dir():
        raise FileNotFoundError(
            f"Baseline cache directory not found ({cache_root}); pass --base-dir explicitly."
        )
    candidates = [
        child
        for child in sorted(cache_root.iterdir())
        if child.is_dir() and (child / "summary.json").is_file()
    ]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise FileNotFoundError(
            f"No cached baseline runs found under {cache_root}; pass --base-dir explicitly."
        )
    raise ValueError(
        f"Multiple cached baseline runs found under {cache_root}: "
        f"{[c.name for c in candidates]}; pass --base-dir explicitly."
    )


def _build_three_way_judge_prompt(
    *,
    book: str,
    chapter_id: int,
    raw_ref: str,
    cand_refs: dict[str, str],
) -> str:
    labels = sorted(cand_refs.keys())
    prompt_lines = [
        "Bạn là chuyên gia thẩm định bản dịch tiểu thuyết tiên hiệp Trung-Việt độc lập.",
        f"Hãy đọc nguyên tác `{raw_ref}` và 3 bản dịch ẩn danh của chương `{book}` Ch.{chapter_id}: "
        + ", ".join(f"`{cand_refs[lbl]}`" for lbl in labels)
        + ".",
        "Chấm điểm MỖI ứng viên theo thang 1-10 cho 5 tiêu chí:",
        "- `semantic_fidelity` (25%): độ chính xác ngữ nghĩa, không bỏ sót/bịa đặt.",
        "- `vietnamese_fluency` (25%): độ mượt, tự nhiên tiếng Việt.",
        "- `xianxia_register` (20%): sắc thái cổ phong tiên hiệp.",
        "- `pronoun_consistency` (15%): nhất quán xưng hô, không lọt đại từ hiện đại.",
        "- `grammar_typography` (15%): ngữ pháp, chính tả, dấu câu.",
        "",
        "Chỉ trả về DUY NHẤT một khối JSON hợp lệ theo schema:",
        "```json",
        json.dumps(
            {
                "scores": {
                    lbl: {
                        "semantic_fidelity": 0,
                        "vietnamese_fluency": 0,
                        "xianxia_register": 0,
                        "pronoun_consistency": 0,
                        "grammar_typography": 0,
                        "comment": "nhận xét ngắn",
                    }
                    for lbl in labels
                }
            },
            indent=2,
            ensure_ascii=False,
        ),
        "```",
    ]
    return "\n".join(prompt_lines) + "\n"


def _format_acceptance_report(
    *,
    judge_model: str,
    base_dir: Path,
    sft_dir: Path,
    base_summary: dict[str, Any],
    sft_summary: dict[str, Any],
    means: dict[str, dict[str, float]],
    chapter_rows: list[dict[str, Any]],
    gates: dict[str, Any],
) -> str:
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    base_ref = _sanitize_for_markdown(str(base_dir))
    sft_ref = _sanitize_for_markdown(str(sft_dir))
    lines = [
        "# Phase 3 Tiên Hiệp SFT — Tier 1 Blind 3-Way Acceptance Report",
        "",
        f"- **Generated:** {timestamp}",
        f"- **Judge Model:** `{judge_model}`",
        f"- **Base Dir:** `{base_ref}`",
        f"- **SFT Dir:** `{sft_ref}`",
        f"- **Chapters Judged:** {len(chapter_rows)}",
        f"- **Next Action:** **`{gates['next_action']}`**",
        "",
        "## 1. Gate Summary",
        "",
        "| Metric | Value |",
        "| :--- | ---: |",
        f"| `base` Mean Score | {means['base']['weighted']:.2f} |",
        f"| `sft` Mean Score | {means['sft']['weighted']:.2f} |",
        f"| `agy_reference` Mean Score | {means['agy_reference']['weighted']:.2f} |",
        f"| Delta (`sft - base`) | {gates['delta_vs_base']:+.2f} |",
        f"| Gap (`agy_reference - sft`) | {gates['gap_vs_agy']:+.2f} |",
        f"| SFT Hard Errors | {int(sft_summary.get('hard_errors', 0))} |",
        f"| SFT Avg Decode tok/s | {float(sft_summary.get('avg_decode_tok_s', 0.0)):.2f} |",
        f"| SFT MTP Accept % | {float(sft_summary.get('mtp_accept_pct', 0.0)):.2f}% |",
        f"| Base Would-Escalate Chunks | {int(base_summary.get('would_escalate_chunks', 0))} |",
        f"| SFT Would-Escalate Chunks | {int(sft_summary.get('would_escalate_chunks', 0))} |",
        (
            f"| Tier 2 Chapter Escalated | {gates['tier2_chapter_escalated']} |"
            if gates.get("tier2_chapter_escalated") is not None
            else "| Tier 2 Chapter Escalated | PENDING |"
        ),
        f"| `pass_gate` | `{gates['pass_gate']}` |",
        f"| `close_phase3` | `{gates['close_phase3']}` |",
        "",
        "## 2. Mean Rubric Scores (3-Way Blind)",
        "",
        "| Role | Semantic (25%) | Fluency (25%) | Xianxia (20%) | Pronoun (15%) | Grammar (15%) | Weighted |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for role in _ROLE_ORDER:
        m = means[role]
        lines.append(
            f"| `{role}` | {m['semantic_fidelity']:.2f} | {m['vietnamese_fluency']:.2f} | "
            f"{m['xianxia_register']:.2f} | {m['pronoun_consistency']:.2f} | "
            f"{m['grammar_typography']:.2f} | **{m['weighted']:.2f}** |"
        )

    lines.extend(
        [
            "",
            "## 3. Per-Chapter Weighted Scores",
            "",
            "| Book | Chapter | `base` | `sft` | `agy_reference` | `sft - base` |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for row in chapter_rows:
        b = row["roles"]["base"]["weighted"]
        s = row["roles"]["sft"]["weighted"]
        a = row["roles"]["agy_reference"]["weighted"]
        lines.append(
            f"| `{row['book']}` | {row['chapter_id']} | {b:.2f} | {s:.2f} | {a:.2f} | {s - b:+.2f} |"
        )

    return _sanitize_for_markdown("\n".join(lines).strip() + "\n")


def run_tier1_blind_judge(
    *,
    base_dir: Path,
    sft_dir: Path,
    blind_key_path: Path,
    books_dir: Path,
    judge_model: str = DEFAULT_JUDGE_MODEL,
    out_report: Path = DEFAULT_ACCEPTANCE_REPORT,
    judge_work_dir: Path | None = None,
    tier2_chapter_escalated: int | None = None,
    agy_runner: Any = None,
) -> dict[str, Any]:
    """Score anonymized 3-way (base/sft/agy_reference) chapter bundles and emit gate report."""
    if not blind_key_path.is_file():
        raise FileNotFoundError(f"Blind key not found: {blind_key_path}")
    base_summary_path = base_dir / "summary.json"
    sft_summary_path = sft_dir / "summary.json"
    if not base_summary_path.is_file():
        raise FileNotFoundError(f"Base summary missing: {base_summary_path}")
    if not sft_summary_path.is_file():
        raise FileNotFoundError(f"SFT summary missing: {sft_summary_path}")

    blind_map: dict[str, dict[str, str]] = json.loads(
        blind_key_path.read_text(encoding="utf-8")
    )
    if not isinstance(blind_map, dict) or not blind_map:
        raise ValueError(f"Blind key {blind_key_path} must be a non-empty JSON object.")

    base_summary = json.loads(base_summary_path.read_text(encoding="utf-8"))
    sft_summary = json.loads(sft_summary_path.read_text(encoding="utf-8"))
    bundle_root = judge_work_dir or (DEFAULT_EVAL_DIR / "blind_judge")
    bundle_root.mkdir(parents=True, exist_ok=True)
    agy = agy_runner or AgyRunner()

    catalogs: dict[str, dict[int, Any]] = {}
    chapter_rows: list[dict[str, Any]] = []

    for key in sorted(blind_map.keys()):
        label_map = blind_map[key]
        if set(label_map.keys()) != {"A", "B", "C"} or set(label_map.values()) != set(
            _ROLE_ORDER
        ):
            raise ValueError(
                f"Invalid label mapping for {key!r}: expected A/B/C -> {_ROLE_ORDER}"
            )
        book, cid = _parse_blind_key_entry(key)
        if book not in catalogs:
            cat = load_yaml_model(books_dir / book / "chapters.yaml", ChapterCatalog)
            catalogs[book] = {ch.chapter_id: ch for ch in cat.chapters}
        entry = catalogs[book][cid]

        raw_text = (books_dir / book / "raw" / entry.raw_filename).read_text(
            encoding="utf-8"
        )
        texts_by_role = {
            "base": (base_dir / f"{book}-ch{cid:04d}.txt").read_text(encoding="utf-8"),
            "sft": (sft_dir / f"{book}-ch{cid:04d}.txt").read_text(encoding="utf-8"),
            "agy_reference": (
                books_dir / book / "translations" / entry.translation_filename
            ).read_text(encoding="utf-8"),
        }

        chapter_bundle = bundle_root / f"{book}-ch{cid:04d}"
        chapter_bundle.mkdir(parents=True, exist_ok=True)
        raw_path = chapter_bundle / "raw.md"
        atomic_write_text(raw_path, raw_text.strip() + "\n")
        cand_refs: dict[str, str] = {}
        for lbl in ("A", "B", "C"):
            cand_path = chapter_bundle / f"candidate_{lbl}.md"
            role = label_map[lbl]
            atomic_write_text(
                cand_path,
                f"# Candidate {lbl}\n\n{texts_by_role[role].strip()}\n",
            )
            cand_refs[lbl] = _prompt_file_ref(cand_path)

        prompt = _build_three_way_judge_prompt(
            book=book,
            chapter_id=cid,
            raw_ref=_prompt_file_ref(raw_path),
            cand_refs=cand_refs,
        )
        atomic_write_text(chapter_bundle / "judge-prompt.md", prompt)

        res = agy.run_phase(
            phase="blind_judge",
            workspace=chapter_bundle,
            prompt=prompt,
            model=judge_model,
        )
        if res.timed_out or res.cancelled or res.exit_code != 0:
            detail = res.failure_detail or (
                "timed out"
                if res.timed_out
                else "cancelled"
                if res.cancelled
                else f"exit_code={res.exit_code}"
            )
            raise RuntimeError(f"Blind judge failed for {key}: {detail}")

        parsed = _extract_judge_scores(res)
        _validate_judge_scores(parsed, ["A", "B", "C"])
        role_scores: dict[str, dict[str, Any]] = {}
        for lbl, role in label_map.items():
            crit = parsed["scores"][lbl]
            role_scores[role] = {
                **{k: float(crit[k]) for k in RUBRIC_WEIGHTS},
                "weighted": compute_weighted_score(crit),
                "comment": str(crit.get("comment") or ""),
            }
        chapter_rows.append(
            {
                "key": key,
                "book": book,
                "chapter_id": cid,
                "roles": role_scores,
            }
        )

    means: dict[str, dict[str, float]] = {}
    for role in _ROLE_ORDER:
        n = len(chapter_rows)
        means[role] = {
            **{
                k: round(sum(r["roles"][role][k] for r in chapter_rows) / n, 2)
                for k in RUBRIC_WEIGHTS
            },
            "weighted": round(
                sum(r["roles"][role]["weighted"] for r in chapter_rows) / n, 2
            ),
        }

    gates = evaluate_phase3_gates(
        base_score=means["base"]["weighted"],
        sft_score=means["sft"]["weighted"],
        agy_score=means["agy_reference"]["weighted"],
        hard_errors=int(sft_summary.get("hard_errors", 0)),
        avg_decode_tok_s=float(sft_summary.get("avg_decode_tok_s", 0.0)),
        base_would_escalate=int(base_summary.get("would_escalate_chunks", 0)),
        sft_would_escalate=int(sft_summary.get("would_escalate_chunks", 0)),
        tier2_chapter_escalated=tier2_chapter_escalated,
    )

    payload = {
        "judge_model": judge_model,
        "chapters_judged": len(chapter_rows),
        "means": means,
        "gates": gates,
        "chapters": chapter_rows,
        "report_path": _sanitize_for_markdown(str(out_report)),
    }
    atomic_write_text(
        bundle_root / "tier1-blind-judge-results.json",
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
    )
    report_md = _format_acceptance_report(
        judge_model=judge_model,
        base_dir=base_dir,
        sft_dir=sft_dir,
        base_summary=base_summary,
        sft_summary=sft_summary,
        means=means,
        chapter_rows=chapter_rows,
        gates=gates,
    )
    atomic_write_text(out_report, report_md)
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.phase3_sft.eval_holdout_ab")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scr = sub.add_parser("screen-checkpoints")
    p_scr.add_argument("--epoch1-lora", type=Path, required=True)
    p_scr.add_argument("--best-lora", type=Path, required=True)
    p_scr.add_argument("--books-dir", type=Path, default=REPO_ROOT / "books")
    p_scr.add_argument("--port", type=int, default=1239)
    p_scr.add_argument("--skip-resource-check", action="store_true")

    p_t1 = sub.add_parser("run-tier1")
    p_t1.add_argument("--sft-lora", type=Path, required=True)
    p_t1.add_argument("--books-dir", type=Path, default=REPO_ROOT / "books")
    p_t1.add_argument("--port", type=int, default=1239)
    p_t1.add_argument("--refresh-baseline", action="store_true")
    p_t1.add_argument("--skip-resource-check", action="store_true")

    p_t2 = sub.add_parser("run-tier2")
    p_t2.add_argument("--sft-lora", type=Path, required=True)
    p_t2.add_argument("--books-dir", type=Path, default=REPO_ROOT / "books")
    p_t2.add_argument("--skip-resource-check", action="store_true")

    p_j = sub.add_parser("judge-tier1")
    p_j.add_argument("--base-dir", type=Path, default=None)
    p_j.add_argument("--sft-dir", type=Path, default=DEFAULT_EVAL_DIR / "tier1_sft")
    p_j.add_argument(
        "--blind-key", type=Path, default=DEFAULT_EVAL_DIR / "blind_3way_key.json"
    )
    p_j.add_argument("--books-dir", type=Path, default=REPO_ROOT / "books")
    p_j.add_argument("--judge-model", type=str, default=DEFAULT_JUDGE_MODEL)
    p_j.add_argument("--out-report", type=Path, default=DEFAULT_ACCEPTANCE_REPORT)
    p_j.add_argument("--tier2-chapter-escalated", type=int, default=None)

    args = parser.parse_args(argv)

    if args.command == "judge-tier1":
        base_dir = _resolve_default_base_dir(args.base_dir)
        result = run_tier1_blind_judge(
            base_dir=base_dir,
            sft_dir=args.sft_dir,
            blind_key_path=args.blind_key,
            books_dir=args.books_dir,
            judge_model=args.judge_model,
            out_report=args.out_report,
            tier2_chapter_escalated=args.tier2_chapter_escalated,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if not args.skip_resource_check:
        res_status = check_local_gpu_resources(check_path=REPO_ROOT)
        if not res_status["ok"]:
            _print_resource_guard_failure(res_status)
            return 2

    models_dir = _default_user_home() / ".local" / "llama-server" / "models"
    base_gguf = models_dir / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf"
    mtp_gguf = models_dir / "mtp-gemma-4-26B-A4B-it.gguf"

    if args.command == "screen-checkpoints":
        screen_slices = (
            {
                "name": "kl_84",
                "book": "kiem-lai",
                "chapters": (84,),
                "snapshot": "chapter-0050.yaml",
            },
            {
                "name": "gz_1500",
                "book": "gou-zai-chu-sheng-mo-men-dang-ren-cai",
                "chapters": (1500,),
                "snapshot": "chapter-1470.yaml",
            },
        )
        rows = []
        for name, lora in (("epoch1", args.epoch1_lora), ("best", args.best_lora)):
            res = _run_pure_local_slice(
                books_dir=args.books_dir,
                slices=screen_slices,
                out_dir=DEFAULT_EVAL_DIR / "screen" / name,
                base_gguf=base_gguf,
                mtp_gguf=mtp_gguf,
                lora_gguf=lora,
                port=args.port,
            )
            rows.append({"name": name, "lora": str(lora), **res})
        winner = select_winning_checkpoint(rows)
        print(
            json.dumps(
                {"winner": winner, "candidates": rows}, indent=2, ensure_ascii=False
            )
        )
        return 0

    if args.command == "run-tier1":
        snap_hashes = {
            sl["name"]: _file_sha256(
                args.books_dir
                / sl["book"]
                / "checkpoints"
                / "glossary-snapshots"
                / sl["snapshot"]
            )
            for sl in EVAL_SLICES
        }
        cache_key = build_baseline_cache_key(
            base_gguf_id=base_gguf.name,
            prompt_hash=_compute_eval_prompt_hash(REPO_ROOT),
            snapshot_hashes=snap_hashes,
        )
        base_dir = DEFAULT_EVAL_DIR / "baseline_cache" / cache_key
        if (base_dir / "summary.json").is_file() and not args.refresh_baseline:
            base_summary = json.loads(
                (base_dir / "summary.json").read_text(encoding="utf-8")
            )
        else:
            base_summary = _run_pure_local_slice(
                books_dir=args.books_dir,
                slices=EVAL_SLICES,
                out_dir=base_dir,
                base_gguf=base_gguf,
                mtp_gguf=mtp_gguf,
                lora_gguf=None,
                port=args.port,
            )
        sft_dir = DEFAULT_EVAL_DIR / "tier1_sft"
        sft_summary = _run_pure_local_slice(
            books_dir=args.books_dir,
            slices=EVAL_SLICES,
            out_dir=sft_dir,
            base_gguf=base_gguf,
            mtp_gguf=mtp_gguf,
            lora_gguf=args.sft_lora,
            port=args.port,
        )
        if (
            sft_summary["mtp_accept_pct"] < 22.0
            or sft_summary["avg_decode_tok_s"] < 65.0
        ):
            sft_dir = DEFAULT_EVAL_DIR / "tier1_sft_mtp_off"
            sft_summary = _run_pure_local_slice(
                books_dir=args.books_dir,
                slices=EVAL_SLICES,
                out_dir=sft_dir,
                base_gguf=base_gguf,
                mtp_gguf=None,
                lora_gguf=args.sft_lora,
                port=args.port,
            )
        blind_map = {
            f"{sl['book']}:ch{cid}": shuffle_three_way_labels(
                book=sl["book"], chapter_id=cid
            )
            for sl in EVAL_SLICES
            for cid in sl["chapters"]
        }
        atomic_write_text(
            DEFAULT_EVAL_DIR / "blind_3way_key.json",
            json.dumps(blind_map, indent=2, ensure_ascii=False) + "\n",
        )
        print(
            json.dumps(
                {
                    "cache_key": cache_key,
                    "base_dir": str(base_dir),
                    "sft_dir": str(sft_dir),
                    "base": base_summary,
                    "sft": sft_summary,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    # Tier 2 end-to-end orchestrator smoke on Ch.84-85 + Ch.1077, 1081
    smoke_jobs = (
        ("ch84_85", 84, 85, "chapter-0050.yaml"),
        ("ch1077", 1077, 1077, "chapter-1050.yaml"),
        ("ch1081", 1081, 1081, "chapter-1050.yaml"),
    )
    overall_rc = 0
    job_summaries: list[dict[str, Any]] = []
    for tag, start_ch, end_ch, snap in smoke_jobs:
        target = DEFAULT_EVAL_DIR / f"tier2_smoke_{tag}"
        clone_cmd = [
            sys.executable,
            str(REPO_ROOT / "tools" / "clone_book_benchmark.py"),
            "--source",
            str(args.books_dir / "kiem-lai"),
            "--target",
            str(target),
            "--slug",
            f"phase3-t2-{tag}",
            "--keep-glossary",
            "--start-chapter",
            str(start_ch),
            "--end-chapter",
            str(end_ch),
            "--glossary-snapshot",
            str(
                args.books_dir
                / "kiem-lai"
                / "checkpoints"
                / "glossary-snapshots"
                / snap
            ),
        ]
        subprocess.run(clone_cmd, check=True)
        orch_cmd = [
            sys.executable,
            str(REPO_ROOT / "main.py"),
            "orchestrate",
            "--workspace",
            str(target),
            "--start-at",
            "translate",
            "--stop-after",
            "translate",
            "--engine",
            "hybrid",
            "--hybrid-glossary-mode",
            "off",
            "--llama-lora",
            str(args.sft_lora),
            "-y",
            "--json",
        ]
        rc = subprocess.run(orch_cmd, check=False).returncode
        if rc != 0:
            overall_rc = rc
        run_summaries = sorted(
            target.glob("reports/runs/*/run_summary.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        ch_escalated: int | None = None
        if run_summaries:
            rs_data = json.loads(run_summaries[0].read_text(encoding="utf-8"))
            hs = rs_data.get("hybrid_summary") or {}
            routed = hs.get("agy_chapters_routed") or {}
            if "chapter_escalated" in routed:
                ch_escalated = int(routed["chapter_escalated"])
        job_summaries.append(
            {
                "tag": tag,
                "returncode": rc,
                "workspace": str(target),
                "chapter_escalated": ch_escalated,
            }
        )
    all_escalated = [j["chapter_escalated"] for j in job_summaries]
    total_escalated = (
        sum(int(v) for v in all_escalated)
        if all_escalated and all(v is not None for v in all_escalated)
        else None
    )
    tier2_summary = {
        "overall_rc": overall_rc,
        "tier2_chapter_escalated": total_escalated,
        "jobs": job_summaries,
    }
    atomic_write_text(
        DEFAULT_EVAL_DIR / "tier2_summary.json",
        json.dumps(tier2_summary, indent=2, ensure_ascii=False) + "\n",
    )
    print(json.dumps(tier2_summary, indent=2, ensure_ascii=False))
    return overall_rc


if __name__ == "__main__":
    raise SystemExit(main())
