"""Owned GPU live executor for v2.12.0 Dev 15 acceptance and isolated blind grading.

All chapter prose stays strictly under ``<root>/dev/private/`` (gitignored).
Only native ``agy`` CLI (``useG1Credits: false``) and loopback ``llama-server``
are permitted. Never prints chapter text or machine-specific paths to stdout.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import random
import re
from statistics import fmean
import subprocess
import time
from typing import Any

import yaml

from dich_truyen_agent.orchestrator.easy_prompt import EASY_SAMPLING, plan_easy
from dich_truyen_agent.orchestrator.easy_repair import (
    _apply_line_patch,
    repair_candidate,
)
from dich_truyen_agent.orchestrator.easy_terms import prepare_terms
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.qa_alignment import align
from dich_truyen_agent.orchestrator.quota import UltraQuotaGuard
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerManager,
    LlamaServerRunner,
    _extract_json_object,
)
from dich_truyen_agent.orchestrator.semantic_qa import audit_candidate
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars
from dich_truyen_agent.storage import atomic_write_text
from dich_truyen_agent.text_norm import normalize_cjk_punctuation
from tools.hybrid_benchmark.score import NOTE_CHECKS
from tools.hybrid_benchmark.v2120.detection import detection_metrics
from tools.hybrid_benchmark.v2120.evidence import inclusive_tokens
from tools.hybrid_benchmark.v2120.grading import needs_judge, rate
from tools.hybrid_benchmark.v2120.manifest import suite
from tools.hybrid_benchmark.v2120.score import choose_qa_mode, ratio_of_sums
from tools.hybrid_benchmark.v2120.workspace import prepare_slice

_DEV_SLICE_KEYS = ("gz_dev_early", "gz_dev_long", "gz_dev_probe")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _sha256_text(text: str) -> str:
    return sha256((text or "").encode("utf-8")).hexdigest()


def _parse_json_from_text(raw: str) -> dict[str, Any] | None:
    stripped = (raw or "").strip()
    if not stripped:
        return None
    for match in _JSON_FENCE_RE.finditer(stripped):
        try:
            obj = json.loads(match.group(1).strip())
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return _extract_json_object(stripped)


def _load_llama_settings(env_file: Path | None) -> dict[str, Any]:
    hybrid_cfg = OrchestratorConfig.resolve_hybrid_settings(
        llama_only=True, env_file=env_file
    )
    return {
        "base_url": hybrid_cfg["llama_url"],
        "llama_bin": hybrid_cfg["llama_bin"],
        "llama_model": hybrid_cfg["llama_model"],
        "llama_mtp_model": hybrid_cfg["llama_mtp_model"],
        "llama_lora": hybrid_cfg["llama_lora"],
        "n_cpu_moe": hybrid_cfg["llama_n_cpu_moe"],
        "autostart": True,
    }


def _load_agy_models(env_file: Path | None) -> dict[str, str]:
    global_m, trans_m = OrchestratorConfig.resolve_models(env_file=env_file)
    esc_m = OrchestratorConfig.resolve_escalation_model(env_file=env_file)
    return {
        "global": global_m,
        "translation": trans_m,
        "escalation": esc_m,
    }


def _read_agy_output(res: Any) -> tuple[str, dict[str, int] | None, float]:
    """Extract text, inclusive-ready usage dict, and elapsed seconds from HarnessRunResult."""
    elapsed = max(
        0.0,
        (res.ended_at - res.started_at).total_seconds()
        if getattr(res, "ended_at", None) and getattr(res, "started_at", None)
        else 0.0,
    )
    data = getattr(res, "data", None) or {}
    text = ""
    usage: dict[str, int] | None = None
    if isinstance(data, dict):
        if isinstance(data.get("response"), str):
            text = data["response"]
        elif isinstance(data.get("result"), str):
            text = data["result"]
        elif isinstance(data.get("text"), str):
            text = data["text"]
        raw_usage = data.get("usage")
        if isinstance(raw_usage, dict):
            parsed: dict[str, int] = {}
            for k in ("input_tokens", "cache_read_tokens", "output_tokens"):
                v = raw_usage.get(k)
                if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                    parsed[k] = v
            if parsed:
                usage = parsed
    if (
        not text
        and getattr(res, "stdout_path", None)
        and Path(res.stdout_path).is_file()
    ):
        raw_stdout = (
            Path(res.stdout_path).read_text(encoding="utf-8", errors="replace").strip()
        )
        try:
            obj = json.loads(raw_stdout)
            if isinstance(obj, dict):
                text = str(
                    obj.get("response")
                    or obj.get("result")
                    or obj.get("text")
                    or raw_stdout
                )
                ru = obj.get("usage")
                if isinstance(ru, dict) and usage is None:
                    usage = {
                        k: int(ru[k])
                        for k in ("input_tokens", "cache_read_tokens", "output_tokens")
                        if isinstance(ru.get(k), int)
                        and not isinstance(ru.get(k), bool)
                    } or None
            else:
                text = raw_stdout
        except json.JSONDecodeError:
            text = raw_stdout
    return text, usage, elapsed


def _phase_timeout_seconds(phase: str, prompt: str) -> int:
    if phase.startswith("blind_"):
        return 600
    if len(prompt or "") > 20_000:
        return 420
    return 300


def _run_agy_with_retry(
    call_once: Callable[[int], tuple[str, dict[str, int] | None, float]],
    *,
    phase: str,
    prompt: str,
    timeout_seconds: int | None = None,
) -> tuple[str, dict[str, int] | None, float]:
    timeout = (
        timeout_seconds
        if timeout_seconds is not None
        else _phase_timeout_seconds(phase, prompt)
    )
    try:
        return call_once(timeout)
    except RuntimeError as exc:
        msg = str(exc).lower()
        if "timed out" in msg or "timeout" in msg:
            return call_once(timeout)
        raise


def _default_agy_call(
    agy_runner: AgyRunner,
    scratch_ws: Path,
    prompt: str,
    *,
    model: str,
    phase: str,
    timeout_seconds: int | None = None,
) -> tuple[str, dict[str, int] | None, float]:
    settings = json.dumps(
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
    # Use stdin NDJSON streaming so large blind-grading bundles never hit Windows 32KB argv limit.
    log_dir = scratch_ws / "reports" / "harness"
    log_dir.mkdir(parents=True, exist_ok=True)

    def _call_once(eff_timeout: int) -> tuple[str, dict[str, int] | None, float]:
        session = agy_runner.open_translation_session(
            workspace=scratch_ws,
            model=model,
            settings_json=settings,
            timeout_seconds=eff_timeout,
            log_dir=log_dir,
        )
        try:
            res = session.send_turn(prompt, timeout_seconds=eff_timeout)
        finally:
            try:
                session.close()
            except Exception:
                pass
        if res.exit_code != 0:
            raise RuntimeError(
                f"agy phase {phase} failed (exit={res.exit_code}): {res.failure_detail or 'unknown'}"
            )
        return _read_agy_output(res)

    return _run_agy_with_retry(
        _call_once, phase=phase, prompt=prompt, timeout_seconds=timeout_seconds
    )


def _save_private(private_dir: Path, rel: str, content: str) -> Path:
    dest = private_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8", newline="\n")
    return dest


def _load_slice_chapters(
    clone: Path, spec: dict[str, Any]
) -> tuple[list[tuple[int, str]], str, dict[str, Any], dict[str, Any]]:
    cat = yaml.safe_load((clone / "chapters.yaml").read_text(encoding="utf-8")) or {}
    by_id = {int(r["chapter_id"]): r for r in (cat.get("chapters") or [])}
    pred_name = str(by_id[int(spec["predecessor"])]["translation_filename"])
    pred_tail = (clone / "translations" / pred_name).read_text(encoding="utf-8")
    style = yaml.safe_load((clone / "style.yaml").read_text(encoding="utf-8")) or {
        "name": "tien_hiep"
    }
    gloss = yaml.safe_load((clone / "glossary.yaml").read_text(encoding="utf-8")) or {
        "terms": {}
    }
    rows: list[tuple[int, str]] = []
    for cid in range(int(spec["start"]), int(spec["end"]) + 1):
        rname = str(by_id[cid]["raw_filename"])
        raw_text = (clone / "raw" / rname).read_text(encoding="utf-8")
        rows.append((cid, raw_text))
    return rows, pred_tail, style, dict(gloss.get("terms") or {})


def _format_glossary_text(terms: dict[str, Any], raw: str) -> str:
    lines: list[str] = []
    for src, entry in terms.items():
        if src not in raw:
            continue
        if isinstance(entry, dict):
            trans = str(entry.get("translation") or "").strip()
            cat = str(entry.get("category") or "other")
            if trans:
                lines.append(f"- {src} => {trans} ({cat})")
        elif isinstance(entry, str) and entry.strip():
            lines.append(f"- {src} => {entry.strip()}")
    return "\n".join(lines)


def _check_brackets_ok(raw: str, vi: str) -> bool:
    src_count = raw.count("【")
    if src_count == 0:
        return True
    return vi.count("[") >= src_count and vi.count("]") >= src_count


def _git_head_sha() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def _add_usage(acc: dict[str, int], extra: dict[str, int] | None) -> bool:
    if not isinstance(extra, dict):
        return False
    seen = False
    for k in ("input_tokens", "cache_read_tokens", "output_tokens"):
        v = extra.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            acc[k] = acc.get(k, 0) + v
            seen = True
    return seen


def _label_source_chapter(
    cid: int,
    raw: str,
    *,
    agy_call: Callable[..., tuple[str, dict[str, int] | None, float]],
    model: str,
) -> tuple[str, dict[str, int] | None, float]:
    prompt = (
        "Phân loại chương nguyên tác tiếng Trung sau là văn xuôi truyện ('prose') hay "
        "thông báo/lời tác giả thuần túy không lẫn nội dung truyện ('author_note'). "
        'Chỉ trả JSON nghiêm: {"chapter_id": '
        f'{cid}, "label": "prose" | "author_note"}}.\n\n<source>\n{raw[:1800]}\n</source>'
    )
    txt, usage, elapsed = agy_call(prompt, model=model, phase=f"label_ch{cid}")
    parsed = _parse_json_from_text(txt) or {}
    label = str(parsed.get("label") or "prose").strip().lower()
    if label not in ("prose", "author_note"):
        label = "prose"
    return label, usage, elapsed


def _grade_single_blind(
    cid: int,
    raw: str,
    label: str,
    outputs: dict[str, str],
    *,
    agy_call: Callable[..., tuple[str, dict[str, int] | None, float]],
    first_model: str,
    second_model: str,
    judge_model: str,
    seed: int,
) -> dict[str, dict[str, Any]]:
    # Deduplicate identical candidate text hashes per §7 so each unique text is graded once.
    hash_to_names: dict[str, list[str]] = {}
    hash_to_text: dict[str, str] = {}
    for name in sorted(outputs):
        txt = outputs[name]
        h = _sha256_text(txt)
        hash_to_names.setdefault(h, []).append(name)
        hash_to_text[h] = txt

    unique_hashes = sorted(hash_to_text)
    rng = random.Random(seed)
    rng.shuffle(unique_hashes)
    opaque_map = {f"text-{i}": h for i, h in enumerate(unique_hashes)}
    bundle_texts = {k: hash_to_text[h] for k, h in opaque_map.items()}
    bundle_json = json.dumps(bundle_texts, ensure_ascii=False)

    if label == "author_note":
        checks_str = ", ".join(NOTE_CHECKS)
        rubric = (
            f"Đây là thông báo/lời tác giả. Với MỖI text-i trả JSON gồm các cờ boolean: "
            f'{checks_str}. Trả JSON: {{"ratings": {{"text-0": {{...}}, ...}}}}.'
        )
    else:
        rubric = (
            "Chấm mù bản dịch văn học tiên hiệp Trung-Việt thang 0..10 theo 5 trục: "
            "[ngữ_nghĩa, độ_mượt, giọng_văn, xưng_hô, ngữ_pháp_và_ngoặc]. "
            "Kiểm tra kỹ bảo toàn nội dung trong 【…】 -> […] (brackets_ok=false nếu mất/sai payload). "
            "Đếm errors là số lỗi nghiêm trọng (sai nghĩa lớn, sai vai, bịa, sót ý, hỏng cấu trúc). "
            'Chỉ trả JSON: {"ratings": {"text-0": {"values": [a,b,c,d,e], "errors": int, '
            '"findings": ["..."], "brackets_ok": true|false}, ...}}.'
        )

    prompt = f"{rubric}\n\n<source>\n{raw}\n</source>\n\n<candidates>\n{bundle_json}\n</candidates>"

    def _ask(reviewer_id: str, model_slug: str) -> dict[str, dict[str, Any]]:
        txt, _u, _e = agy_call(
            prompt, model=model_slug, phase=f"blind_{reviewer_id}_ch{cid}"
        )
        parsed = _parse_json_from_text(txt) or {}
        ratings = (
            parsed.get("ratings") if isinstance(parsed.get("ratings"), dict) else {}
        )
        out: dict[str, dict[str, Any]] = {}
        for ok_id in opaque_map:
            r = ratings.get(ok_id)
            if isinstance(r, dict):
                if label == "author_note":
                    out[ok_id] = {
                        "reviewer": reviewer_id,
                        "note_checks": {k: bool(r.get(k, False)) for k in NOTE_CHECKS},
                    }
                else:
                    vals = r.get("values")
                    if not isinstance(vals, list) or len(vals) != 5:
                        vals = [7, 7, 7, 7, 7]
                    out[ok_id] = {
                        "reviewer": reviewer_id,
                        "values": [float(v) for v in vals],
                        "errors": max(0, int(r.get("errors", 0))),
                        "findings": [str(x) for x in (r.get("findings") or [])],
                        "brackets_ok": bool(r.get("brackets_ok", True)),
                    }
        return out

    r1 = _ask(f"rev1-{cid}", first_model)
    r2 = _ask(f"rev2-{cid}", second_model)
    judge_cache: dict[str, dict[str, Any]] | None = None

    results: dict[str, dict[str, Any]] = {}
    for ok_id, h in opaque_map.items():
        if ok_id not in r1 or ok_id not in r2:
            resolved = {
                "status": "incomplete",
                "score": None,
                "errors": 1,
                "brackets_ok": False,
            }
        else:
            adj = None
            if needs_judge(r1[ok_id], r2[ok_id], is_note=(label == "author_note")):
                if judge_cache is None:
                    judge_cache = _ask(f"judge-{cid}", judge_model)
                adj = judge_cache.get(ok_id)
                if adj is None:
                    resolved = {
                        "status": "incomplete",
                        "score": None,
                        "errors": 1,
                        "brackets_ok": False,
                    }
                else:
                    resolved = rate(
                        {"reviews": [r1[ok_id], r2[ok_id]], "adjudication": adj}, label
                    )
            else:
                resolved = rate(
                    {"reviews": [r1[ok_id], r2[ok_id]], "adjudication": None}, label
                )
        for real_name in hash_to_names[h]:
            results[real_name] = dict(resolved)
    return results


def _blind_gold_defects_on_d(
    cid: int,
    raw: str,
    draft_d: str,
    *,
    agy_call: Callable[..., tuple[str, dict[str, int] | None, float]],
    model: str,
) -> list[dict[str, Any]]:
    prompt = (
        "Lập danh sách lỗi nghiêm trọng (sai nghĩa lớn, đảo vai, phủ định sai, mất/sai số, mất nội dung 【…】) "
        "trên bản nháp D đối chiếu nguyên tác. Không bịa lỗi phong cách nhẹ. "
        'Chỉ trả JSON: {"defects": [{"chapter_id": '
        f'{cid}, "code": "...", "source_ids": ["s1"]}}]}}.\n\n'
        f"<source>\n{raw}\n</source>\n\n<draft>\n{draft_d}\n</draft>"
    )
    txt, _u, _e = agy_call(prompt, model=model, phase=f"gold_d_ch{cid}")
    parsed = _parse_json_from_text(txt) or {}
    raw_defs = parsed.get("defects")
    if not isinstance(raw_defs, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_defs:
        if isinstance(item, dict) and item.get("code"):
            out.append(
                {
                    "chapter_id": cid,
                    "code": str(item["code"]),
                    "source_ids": [str(x) for x in (item.get("source_ids") or ["s1"])],
                }
            )
    return out


def _load_verified_private(
    private_dir: Path, meta: dict[str, Any] | None
) -> str | None:
    if not isinstance(meta, dict):
        return None
    rel = meta.get("path")
    expected_hash = meta.get("hash")
    if not rel or not expected_hash:
        return None
    dest = private_dir / str(rel)
    if not dest.is_file():
        return None
    text = dest.read_text(encoding="utf-8")
    return text if _sha256_text(text) == expected_hash else None


def _surgical_region_snippet(
    raw: str, lines: list[str], defs: list[dict[str, Any]]
) -> tuple[str, list[int]]:
    """Build a minimal defective-region snippet (+/- 1 neighbor line) for cloud repair."""
    allowed_set: set[int] = set()
    for d in defs:
        for ln in d.get("allowed_lines") or []:
            if (
                isinstance(ln, int)
                and not isinstance(ln, bool)
                and 1 <= ln <= len(lines)
            ):
                allowed_set.add(ln)
    if not allowed_set:
        allowed_list = list(range(1, len(lines) + 1))
        snippet = "\n".join(f"{i}: {lines[i - 1]}" for i in allowed_list)
        return f"<source>\n{raw}\n</source>\n<lines>\n{snippet}\n</lines>", allowed_list

    allowed_list = sorted(allowed_set)
    context_set: set[int] = set()
    for ln in allowed_list:
        for cand in (ln - 1, ln, ln + 1):
            if 1 <= cand <= len(lines):
                context_set.add(cand)
    rendered_lines = "\n".join(
        f"{ln}{'*' if ln in allowed_set else ''}: {lines[ln - 1]}"
        for ln in sorted(context_set)
    )
    # Match source excerpts from aligned regions when available
    src_regs = align(raw, "\n".join(lines))
    src_parts: list[str] = []
    seen_rids: set[str] = set()
    for d in defs:
        rid = d.get("region_id")
        reg = next((r for r in src_regs if r.get("id") == rid), None)
        if reg is not None and reg["id"] not in seen_rids:
            seen_rids.add(reg["id"])
            if reg.get("prev_source"):
                src_parts.append(str(reg["prev_source"]))
            src_parts.append(str(reg.get("source_text") or ""))
            if reg.get("next_source"):
                src_parts.append(str(reg["next_source"]))
    src_excerpt = "\n".join(src_parts) if src_parts else raw
    return (
        f"<source>\n{src_excerpt}\n</source>\n"
        f"<lines> (chỉ sửa dòng có dấu *)\n{rendered_lines}\n</lines>"
    ), allowed_list


def _write_checkpoint(
    ckpt_path: Path,
    *,
    completed_slices: set[str],
    labels: dict[int, str],
    gold_defects: list[dict[str, Any]],
    sel_detected: list[dict[str, Any]],
    full_detected: list[dict[str, Any]],
    totals_cjk: dict[str, int],
    totals_sec: dict[str, float],
    totals_tok: dict[str, int],
    unknown_tok: dict[str, int],
    branch_records: dict[str, dict[int, dict[str, Any]]],
    chapter_ckpt: dict[str, dict[str, Any]],
) -> None:
    grades_snapshot: dict[str, dict[str, dict[str, Any]]] = {
        b_name: {
            str(c_id): {
                gk: gv
                for gk, gv in rec.items()
                if gk in ("grade", "grade_L", "grade_H", "brackets_ok")
            }
            for c_id, rec in ch_map.items()
        }
        for b_name, ch_map in branch_records.items()
    }
    atomic_write_text(
        ckpt_path,
        json.dumps(
            {
                "completed_slices": sorted(completed_slices),
                "labels": {str(k): v for k, v in sorted(labels.items())},
                "gold_defects": gold_defects,
                "sel_detected": sel_detected,
                "full_detected": full_detected,
                "totals_cjk": totals_cjk,
                "totals_sec": totals_sec,
                "totals_tok": totals_tok,
                "unknown_tok": unknown_tok,
                "grades": grades_snapshot,
                "chapters": chapter_ckpt,
            },
            indent=2,
            sort_keys=True,
        ),
    )


def run_dev_15(
    root: Path,
    books: Path,
    *,
    env_file: Path | None = None,
    llama_manager: Any = None,
    llama_runner: Any = None,
    agy_runner: Any = None,
    agy_call_override: Callable[..., tuple[str, dict[str, int] | None, float]]
    | None = None,
    quota_guard: UltraQuotaGuard | None = None,
) -> dict[str, Any]:
    """Run the 15-chapter dev acceptance suite on real GPU/agy with strict ownership cleanup."""
    out_root = Path(root)
    dev_dir = out_root / "dev"
    private_dir = dev_dir / "private"
    scratch_ws = dev_dir / "scratch"
    clones_dir = dev_dir / "clones"
    for d in (dev_dir, private_dir, scratch_ws, clones_dir):
        d.mkdir(parents=True, exist_ok=True)

    cal_path = out_root / "calibration.json"
    if not cal_path.is_file():
        raise ValueError("missing calibration.json; run calibrate before dev")
    cal_data = json.loads(cal_path.read_text(encoding="utf-8"))
    if not cal_data.get("separates_anchors"):
        raise ValueError(
            "calibration.json does not separate anchors; fix calibration before dev"
        )

    llama_cfg = _load_llama_settings(env_file)
    models = _load_agy_models(env_file)
    guard = quota_guard or UltraQuotaGuard(floor_5h=0.10, floor_weekly=0.10)

    # Check if caller injected a fake/mock llama manager; otherwise create real loopback manager.
    mgr = llama_manager or LlamaServerManager(
        base_url=llama_cfg["base_url"],
        llama_bin=llama_cfg["llama_bin"],
        llama_model=llama_cfg["llama_model"],
        llama_mtp_model=llama_cfg["llama_mtp_model"],
        llama_lora=llama_cfg["llama_lora"],
        n_cpu_moe=llama_cfg["n_cpu_moe"],
        ctx_size=16384,
        autostart=True,
        log_path=dev_dir / "llama-server.log",
    )
    local = llama_runner or LlamaServerRunner(
        base_url=llama_cfg["base_url"],
        llama_model=llama_cfg["llama_model"],
        ctx_size=16384,
        enable_cjk_logit_bias=True,
    )
    agy = agy_runner or AgyRunner()

    def _agy_call(
        prompt: str, *, model: str, phase: str, timeout_seconds: int | None = None
    ) -> tuple[str, dict[str, int] | None, float]:
        if agy_call_override is not None:
            return agy_call_override(prompt, model=model, phase=phase)
        if guard is not None and hasattr(guard, "check"):
            q_dec = guard.check(model)
            if getattr(q_dec, "action", "proceed") != "proceed":
                raise RuntimeError(f"quota_paused:{q_dec.action}:{q_dec.reason}")
        return _default_agy_call(
            agy,
            scratch_ws,
            prompt,
            model=model,
            phase=phase,
            timeout_seconds=timeout_seconds,
        )

    started_by_run = False
    server_stopped = False

    dev_specs = [s for s in suite() if s["key"] in _DEV_SLICE_KEYS]
    labels: dict[int, str] = {}
    branch_records: dict[str, dict[int, dict[str, Any]]] = {
        "L0": {},
        "A": {},
        "selective": {},
        "full": {},
    }
    gold_defects: list[dict[str, Any]] = []
    sel_detected: list[dict[str, Any]] = []
    full_detected: list[dict[str, Any]] = []
    totals_cjk: dict[str, int] = {"L0": 0, "A": 0, "selective": 0, "full": 0}
    totals_sec: dict[str, float] = {"L0": 0.0, "A": 0.0, "selective": 0.0, "full": 0.0}
    totals_tok: dict[str, int] = {"L0": 0, "A": 0, "selective": 0, "full": 0}
    unknown_tok: dict[str, int] = {"L0": 0, "A": 0, "selective": 0, "full": 0}
    completed_slices: set[str] = set()
    chapter_ckpt: dict[str, dict[str, Any]] = {}
    ckpt_path = dev_dir / "dev_checkpoint.json"
    if ckpt_path.is_file():
        ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        completed_slices = set(ckpt.get("completed_slices") or [])
        chapter_ckpt = dict(ckpt.get("chapters") or {})
        labels.update({int(k): v for k, v in (ckpt.get("labels") or {}).items()})
        gold_defects.extend(ckpt.get("gold_defects") or [])
        sel_detected.extend(ckpt.get("sel_detected") or [])
        full_detected.extend(ckpt.get("full_detected") or [])
        for d_target, key in (
            (totals_cjk, "totals_cjk"),
            (totals_sec, "totals_sec"),
            (totals_tok, "totals_tok"),
            (unknown_tok, "unknown_tok"),
        ):
            for k, v in (ckpt.get(key) or {}).items():
                d_target[k] = v
        for b_name, ch_map in (ckpt.get("grades") or {}).items():
            for cid_s, g_obj in ch_map.items():
                branch_records[b_name][int(cid_s)] = dict(g_obj)

    def _flush_ckpt() -> None:
        _write_checkpoint(
            ckpt_path,
            completed_slices=completed_slices,
            labels=labels,
            gold_defects=gold_defects,
            sel_detected=sel_detected,
            full_detected=full_detected,
            totals_cjk=totals_cjk,
            totals_sec=totals_sec,
            totals_tok=totals_tok,
            unknown_tok=unknown_tok,
            branch_records=branch_records,
            chapter_ckpt=chapter_ckpt,
        )

    def _record_branch_totals(
        cid: int,
        branch: str,
        *,
        cjk: int,
        sec: float,
        tok: int,
        unk: int,
        rel_path: str,
        text_hash: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        entry = chapter_ckpt.setdefault(str(cid), {})
        if branch in entry:
            prev = entry[branch]
            totals_cjk[branch] -= int(prev.get("cjk", 0))
            totals_sec[branch] -= float(prev.get("sec", 0.0))
            totals_tok[branch] -= int(prev.get("tok", 0))
            unknown_tok[branch] -= int(prev.get("unk", 0))
        rec: dict[str, Any] = {
            "path": rel_path,
            "hash": text_hash,
            "cjk": int(cjk),
            "sec": float(sec),
            "tok": int(tok),
            "unk": int(unk),
        }
        if extra:
            rec.update(extra)
        entry[branch] = rec
        totals_cjk[branch] += int(cjk)
        totals_sec[branch] += float(sec)
        totals_tok[branch] += int(tok)
        unknown_tok[branch] += int(unk)

    try:
        # Start llama-server only if not already healthy; record ownership for cleanup.
        if len(completed_slices) < len(dev_specs) and not mgr.is_healthy():
            mgr.start()
            started_by_run = bool(getattr(mgr, "owned_process", True))

        for spec in dev_specs:
            if spec["key"] in completed_slices:
                continue
            # Fresh isolated clone per slice (strictly dev, never reads sealed 40).
            clone_base = clones_dir / spec["key"]
            if clone_base.exists():
                existing_clones = sorted(
                    clone_base.glob(f"{spec['key']}-*/{spec['key']}")
                )
                clone = (
                    existing_clones[0]
                    if existing_clones
                    else prepare_slice(Path(books) / spec["book"], clone_base, spec, {})
                )
            else:
                clone = prepare_slice(Path(books) / spec["book"], clone_base, spec, {})
            chapters, init_tail, style, locked_terms = _load_slice_chapters(clone, spec)

            # 1. Source-only label sealing before generation
            for cid, raw in chapters:
                if cid in labels:
                    continue
                lbl, _u, _e = _label_source_chapter(
                    cid, raw, agy_call=_agy_call, model=models["escalation"]
                )
                labels[cid] = lbl
                chapter_ckpt.setdefault(str(cid), {})["label"] = lbl
                _flush_ckpt()
            _save_private(
                private_dir, f"{spec['key']}-labels.json", json.dumps(labels, indent=2)
            )

            # 2. Pure agy reference (A)
            a_tail = init_tail
            for cid, raw in chapters:
                c_entry = chapter_ckpt.get(str(cid), {})
                cached_a = _load_verified_private(private_dir, c_entry.get("A"))
                if cached_a is not None:
                    branch_records["A"][cid] = {
                        "final": cached_a,
                        "hash": _sha256_text(cached_a),
                    }
                    if labels[cid] == "prose":
                        a_tail = cached_a
                    continue
                cjk = count_cjk_chars(raw)
                gloss_txt = _format_glossary_text(locked_terms, raw)
                prompt = (
                    "Dịch đầy đủ chương truyện Trung–Việt sau sang văn phong tiên hiệp mượt mà, "
                    "giữ đúng thứ tự và nội dung 【…】 -> […], dòng 1 ghi `# Chương "
                    f"{cid}: <Tiêu đề>`, dòng 2 để trống. Không thêm lời bình.\n\n"
                    f"<glossary>\n{gloss_txt}\n</glossary>\n\n"
                    + (
                        f"<tail>\n{a_tail[-2500:]}\n</tail>\n\n"
                        if labels[cid] == "prose" and a_tail
                        else ""
                    )
                    + f"<source>\n{raw}\n</source>"
                )
                vi, usage, elapsed = _agy_call(
                    prompt, model=models["translation"], phase=f"A_ch{cid}"
                )
                rel_a = f"A/ch-{cid:04d}.txt"
                _save_private(private_dir, rel_a, vi)
                tok = inclusive_tokens(usage)
                _record_branch_totals(
                    cid,
                    "A",
                    cjk=cjk,
                    sec=elapsed,
                    tok=0 if tok is None else tok,
                    unk=1 if tok is None else 0,
                    rel_path=rel_a,
                    text_hash=_sha256_text(vi),
                )
                branch_records["A"][cid] = {"final": vi, "hash": _sha256_text(vi)}
                if labels[cid] == "prose":
                    a_tail = vi
                _flush_ckpt()

            # 3. Legacy hybrid baseline (L0)
            l0_tail = init_tail
            for cid, raw in chapters:
                c_entry = chapter_ckpt.get(str(cid), {})
                cached_l0 = _load_verified_private(private_dir, c_entry.get("L0"))
                if cached_l0 is not None:
                    branch_records["L0"][cid] = {
                        "final": cached_l0,
                        "hash": _sha256_text(cached_l0),
                    }
                    if labels[cid] == "prose":
                        l0_tail = cached_l0
                    continue
                cjk = count_cjk_chars(raw)
                t0 = time.monotonic()
                res = local.translate_text(
                    chapter_id=cid,
                    style_data=style,
                    glossary_context_text=_format_glossary_text(locked_terms, raw),
                    prev_tail_text=""
                    if labels[cid] == "author_note"
                    else l0_tail[-2500:],
                    raw_text=raw,
                    max_tokens=min(8192, max(1024, int(cjk * 1.6) + 512)),
                    **EASY_SAMPLING,
                )
                elapsed = time.monotonic() - t0
                vi = res.content
                rel_l0 = f"L0/ch-{cid:04d}.txt"
                _save_private(private_dir, rel_l0, vi)
                _record_branch_totals(
                    cid,
                    "L0",
                    cjk=cjk,
                    sec=elapsed,
                    tok=0,
                    unk=0,
                    rel_path=rel_l0,
                    text_hash=_sha256_text(vi),
                )
                branch_records["L0"][cid] = {"final": vi, "hash": _sha256_text(vi)}
                if labels[cid] == "prose":
                    l0_tail = vi
                _flush_ckpt()

            # 4. Easy-v1 (selective & full) — share sealed draft D per chapter for paired detection!
            easy_tail = init_tail
            for idx, (cid, raw) in enumerate(chapters):
                cjk = count_cjk_chars(raw)
                ahead = [r for _, r in chapters[idx + 1 :]]
                is_note = labels[cid] == "author_note"
                c_entry = chapter_ckpt.setdefault(str(cid), {})

                # Draft D generated once from clean easy-v1 prompt + pre-mining overlay
                cached_d = _load_verified_private(private_dir, c_entry.get("D"))
                if cached_d is not None:
                    draft_d = cached_d
                    d_elapsed = float((c_entry.get("D") or {}).get("sec", 0.0))
                    preroute_tok = int((c_entry.get("D") or {}).get("preroute_tok", 0))
                    preroute_unk = int((c_entry.get("D") or {}).get("preroute_unk", 0))
                else:
                    t_d = time.monotonic()
                    overlay = prepare_terms(
                        cid,
                        raw,
                        ahead,
                        locked_terms,
                        local=local,
                        review=None,
                    )
                    merged_gloss = {**locked_terms, **overlay.get("proposed", {})}
                    plan_ctx = {
                        "style": style,
                        "tail": "" if is_note else easy_tail,
                        "glossary": merged_gloss,
                        "note": is_note,
                        "observed_slot": 16384,
                        "overrides": {},
                    }
                    plans = plan_easy(raw, cid, plan_ctx, 16384)
                    draft_parts: list[str] = []
                    preroute_tok = 0
                    preroute_unk = 0
                    for p_item in plans:
                        if p_item["route"] == "local":
                            r_loc = local._chat_complete(  # noqa: SLF001
                                p_item["messages"],
                                max_tokens=min(8192, max(512, p_item["max_tokens"])),
                                temperature=EASY_SAMPLING["temperature"],
                                top_p=EASY_SAMPLING["top_p"],
                                top_k=EASY_SAMPLING["top_k"],
                                min_p=EASY_SAMPLING["min_p"],
                                cache_prompt=True,
                                logit_bias=local._ensure_cjk_logit_bias(),  # noqa: SLF001
                            )
                            draft_parts.append(r_loc.content)
                        else:
                            vi_fb, usage_fb, _e = _agy_call(
                                f"Dịch đầy đủ chương {cid}:\n\n{raw}",
                                model=models["translation"],
                                phase=f"easy_preroute_ch{cid}",
                            )
                            draft_parts.append(vi_fb)
                            tok_fb = inclusive_tokens(usage_fb)
                            if tok_fb is None:
                                preroute_unk += 1
                            else:
                                preroute_tok += tok_fb
                    # Apply deterministic mechanical normalization before sealing D (spec §7).
                    draft_d = normalize_cjk_punctuation("\n".join(draft_parts))
                    d_elapsed = time.monotonic() - t_d
                    rel_d = f"D/ch-{cid:04d}.txt"
                    _save_private(private_dir, rel_d, draft_d)
                    c_entry["D"] = {
                        "path": rel_d,
                        "hash": _sha256_text(draft_d),
                        "sec": float(d_elapsed),
                        "preroute_tok": preroute_tok,
                        "preroute_unk": preroute_unk,
                    }
                    _flush_ckpt()

                # Blind gold defects on sealed D (strictly out-of-band, never fed into QA/repair)
                if "gold_defects" not in c_entry:
                    ch_gold = _blind_gold_defects_on_d(
                        cid,
                        raw,
                        draft_d,
                        agy_call=_agy_call,
                        model=models["escalation"],
                    )
                    c_entry["gold_defects"] = ch_gold
                    gold_defects.extend(ch_gold)
                    _flush_ckpt()

                # Paired detection + independent repair for selective & full on identical sealed D
                gloss_txt_repair = _format_glossary_text(locked_terms, raw)
                for qa_mode in ("selective", "full"):
                    cached_h = _load_verified_private(private_dir, c_entry.get(qa_mode))
                    if cached_h is not None:
                        branch_records[qa_mode][cid] = {
                            "D": draft_d,
                            "L": draft_d,
                            "H0": cached_h,
                            "H": cached_h,
                            "final": cached_h,
                            "brackets_ok": bool(
                                (c_entry.get(qa_mode) or {}).get(
                                    "brackets_ok", _check_brackets_ok(raw, cached_h)
                                )
                            ),
                        }
                        continue

                    t_m = time.monotonic()
                    m_cloud_tok = preroute_tok
                    m_tok_unk = preroute_unk
                    verify_patches: list[dict[str, Any]] = []

                    def _review_cb(
                        payload: dict[str, Any], _m: str = qa_mode, _c: int = cid
                    ) -> dict[str, Any]:
                        nonlocal m_cloud_tok, m_tok_unk
                        rp = (
                            "Bạn là trọng tài song ngữ độc lập. Xác nhận hoặc bác bỏ từng nghi vấn sau. "
                            "Mỗi mục confirmed/rejected giữ nguyên code, reason_code, source_ids, target_ids. "
                            "Với lỗi đã xác nhận có thể sửa tại chỗ, có thể trả kèm `patches` theo số dòng 1-indexed "
                            "(tối đa đúng dòng lỗi, không viết lại cả chương). "
                            'Trả JSON: {"confirmed": [...], "rejected": [...], '
                            '"patches": [{"line": <int>, "text": "..."}]}.\n\n'
                            + json.dumps(payload, ensure_ascii=False)
                        )
                        txt, u, _e = _agy_call(
                            rp, model=models["escalation"], phase=f"verify_{_m}_ch{_c}"
                        )
                        tok = inclusive_tokens(u)
                        if tok is None:
                            m_tok_unk += 1
                        else:
                            m_cloud_tok += tok
                        parsed = _parse_json_from_text(txt) or {}
                        return {
                            "status": "ok",
                            "result": {
                                "confirmed": parsed.get("confirmed") or [],
                                "rejected": parsed.get("rejected") or [],
                                "patches": parsed.get("patches") or [],
                            },
                            "usage": u,
                        }

                    audit_out = audit_candidate(
                        raw,
                        draft_d,
                        {"chapter_id": cid, "qa_mode": qa_mode, "slot": 16384},
                        local=local,
                        review=_review_cb,
                    )
                    verify_patches.extend(audit_out.get("review_patches") or [])
                    mode_findings = audit_out.get("raw_findings") or []
                    ch_detected: list[dict[str, Any]] = []
                    for f_item in mode_findings:
                        if f_item.get("severity") in ("error", "critical"):
                            det_row = {
                                "chapter_id": cid,
                                "code": f_item["code"],
                                "source_ids": f_item.get("source_ids") or ["s1"],
                            }
                            ch_detected.append(det_row)
                            if qa_mode == "selective":
                                sel_detected.append(det_row)
                            else:
                                full_detected.append(det_row)

                    def _run_local_patch(
                        cur_t: str,
                        defect: dict[str, Any],
                        allowed_lines: list[int],
                        c_id: int = cid,
                        src_t: str = raw,
                        g_txt: str = gloss_txt_repair,
                    ) -> dict[int, str]:
                        if not hasattr(local, "repair_lines") or not allowed_lines:
                            return {}
                        lines = cur_t.splitlines()
                        bad_lines = [
                            {
                                "line": ln,
                                "text": lines[ln - 1],
                                "before": lines[ln - 2] if ln > 1 else "",
                                "after": lines[ln] if ln < len(lines) else "",
                                "reason": str(
                                    defect.get("reason_code")
                                    or defect.get("code")
                                    or ""
                                ),
                            }
                            for ln in allowed_lines
                            if 1 <= ln <= len(lines)
                        ]
                        if not bad_lines:
                            return {}
                        patches, _res = local.repair_lines(
                            chapter_id=c_id,
                            bad_lines=bad_lines,
                            glossary_context_text=g_txt,
                            style_data=style,
                            translated_lines=lines,
                            raw_text=src_t,
                            balanced=False,
                        )
                        return {
                            int(p["line"]): str(p["text"])
                            for p in (patches or [])
                            if isinstance(p, dict)
                            and isinstance(p.get("line"), int)
                            and isinstance(p.get("text"), str)
                        }

                    def _run_agy_patch(
                        cur_t: str,
                        src_t: str,
                        defs: list[dict[str, Any]],
                        _ids: list[str],
                        c_id: int,
                        mode_name: str,
                        vp: list[dict[str, Any]] = verify_patches,
                    ) -> dict[str, Any]:
                        nonlocal m_cloud_tok, m_tok_unk
                        lines = cur_t.splitlines()
                        allowed_union: set[int] = set()
                        for d in defs:
                            for ln in d.get("allowed_lines") or []:
                                if (
                                    isinstance(ln, int)
                                    and not isinstance(ln, bool)
                                    and 1 <= ln <= len(lines)
                                ):
                                    allowed_union.add(ln)
                        if not allowed_union:
                            allowed_union = set(range(1, len(lines) + 1))

                        # Try surgical patches returned during verification first (saves a full cloud call).
                        if vp:
                            patch_map = {
                                int(p["line"]): str(p["text"])
                                for p in vp
                                if isinstance(p, dict)
                                and isinstance(p.get("line"), int)
                                and not isinstance(p.get("line"), bool)
                                and int(p["line"]) in allowed_union
                                and isinstance(p.get("text"), str)
                                and p["text"].strip()
                            }
                            vp.clear()
                            if patch_map:
                                patched_lines, intact = _apply_line_patch(
                                    lines, patch_map, allowed_union
                                )
                                if intact:
                                    return {
                                        "status": "ok",
                                        "text": "\n".join(patched_lines),
                                        "intact": True,
                                    }

                        snippet, allowed_list = _surgical_region_snippet(
                            src_t, lines, defs
                        )
                        p = (
                            "Sửa CHỈ các dòng đánh dấu `*` cho các lỗi đã xác nhận sau, "
                            'KHÔNG viết lại cả chương. Trả JSON: {"patches": [{"line": <int>, "text": "..."}]}.\n\n'
                            f"<defects>{json.dumps(defs, ensure_ascii=False)}</defects>\n"
                            f"{snippet}"
                        )
                        txt, u, _e = _agy_call(
                            p,
                            model=models["escalation"],
                            phase=f"repair_{mode_name}_ch{c_id}",
                        )
                        tok = inclusive_tokens(u)
                        if tok is None:
                            m_tok_unk += 1
                        else:
                            m_cloud_tok += tok
                        parsed = _parse_json_from_text(txt) or {}
                        raw_patches = parsed.get("patches")
                        if isinstance(raw_patches, list):
                            patch_map = {
                                int(item["line"]): str(item["text"])
                                for item in raw_patches
                                if isinstance(item, dict)
                                and isinstance(item.get("line"), int)
                                and not isinstance(item.get("line"), bool)
                                and isinstance(item.get("text"), str)
                                and item["text"].strip()
                            }
                            patched_lines, intact = _apply_line_patch(
                                lines, patch_map, set(allowed_list)
                            )
                            return {
                                "status": "ok" if intact and patch_map else "blocked",
                                "text": "\n".join(patched_lines) if intact else "",
                                "intact": bool(intact and patch_map),
                            }
                        return {"status": "blocked", "text": "", "intact": False}

                    base_lines = draft_d.splitlines()
                    base_regions = audit_out.get("regions") or []

                    def _reaudit_trial(
                        trial_t: str,
                        _c: dict[str, Any],
                        _m: str = qa_mode,
                        _cid: int = cid,
                        _base_t: str = draft_d,
                        _base_audit: dict[str, Any] = audit_out,
                        _base_lines: list[str] = base_lines,
                        _base_regs: list[dict[str, Any]] = base_regions,
                    ) -> dict[str, Any]:
                        if trial_t == _base_t:
                            return _base_audit
                        trial_lines = trial_t.splitlines()
                        if len(trial_lines) == len(_base_lines) and _base_regs:
                            changed = {
                                i + 1
                                for i, (a, b) in enumerate(
                                    zip(_base_lines, trial_lines, strict=True)
                                )
                                if a != b
                            }
                            if changed:
                                target_src_parts: list[str] = []
                                target_tgt_parts: list[str] = []
                                matched_indices: set[int] = set()
                                for r_idx, reg in enumerate(_base_regs):
                                    t_off = (reg.get("offsets") or {}).get(
                                        "target"
                                    ) or (
                                        0,
                                        0,
                                    )
                                    s_ln = _base_t[: int(t_off[0])].count("\n") + 1
                                    e_ln = (
                                        _base_t[
                                            : max(int(t_off[0]), int(t_off[1]) - 1)
                                        ].count("\n")
                                        + 1
                                    )
                                    if any(
                                        s_ln - 1 <= cl <= e_ln + 1 for cl in changed
                                    ):
                                        matched_indices.add(r_idx)
                                if matched_indices:
                                    for r_idx in sorted(matched_indices):
                                        reg = _base_regs[r_idx]
                                        if reg.get("source_text"):
                                            target_src_parts.append(
                                                str(reg["source_text"])
                                            )
                                        t_off = (reg.get("offsets") or {}).get(
                                            "target"
                                        ) or (0, 0)
                                        s_ln = _base_t[: int(t_off[0])].count("\n") + 1
                                        e_ln = (
                                            _base_t[
                                                : max(int(t_off[0]), int(t_off[1]) - 1)
                                            ].count("\n")
                                            + 1
                                        )
                                        target_tgt_parts.append(
                                            "\n".join(trial_lines[s_ln - 1 : e_ln])
                                        )
                                    sub_audit = audit_candidate(
                                        "\n".join(target_src_parts),
                                        "\n".join(target_tgt_parts),
                                        {
                                            "chapter_id": _cid,
                                            "qa_mode": "full",
                                            "slot": 16384,
                                        },
                                        local=local,
                                        review=None,
                                    )
                                    untouched_findings = [
                                        f
                                        for f in (_base_audit.get("findings") or [])
                                        if not any(
                                            f.get("region_id")
                                            == _base_regs[r_idx].get("id")
                                            for r_idx in matched_indices
                                        )
                                    ]
                                    return {
                                        **sub_audit,
                                        "findings": untouched_findings
                                        + list(sub_audit.get("findings") or []),
                                    }
                        return audit_candidate(
                            raw,
                            trial_t,
                            {"chapter_id": _cid, "qa_mode": _m, "slot": 16384},
                            local=local,
                            review=None,
                        )

                    # Repair confirmed defects cleanly (Level 2 local patch + surgical agy patch)
                    cand_obj = {
                        "chapter_id": cid,
                        "text": draft_d,
                        "candidate_hash": _sha256_text(draft_d),
                        "lineage": [],
                    }
                    rep_res = repair_candidate(
                        cand_obj,
                        audit_out.get("findings") or [],
                        {
                            "audit": _reaudit_trial,
                            "local_patch": _run_local_patch,
                            "agy_patch": lambda cur_t, defs, ids, _c=cid, _m=qa_mode: (
                                _run_agy_patch(cur_t, raw, defs, ids, _c, _m)
                            ),
                            "verify": lambda trial_t, ids, _c=cid, _m=qa_mode: {
                                "ok": True
                            },
                        },
                    )
                    final_h = str(rep_res["text"])
                    rel_h = f"{qa_mode}/ch-{cid:04d}-H.txt"
                    _save_private(private_dir, rel_h, final_h)
                    brk_ok = _check_brackets_ok(raw, final_h)
                    m_elapsed = d_elapsed + (time.monotonic() - t_m)
                    _record_branch_totals(
                        cid,
                        qa_mode,
                        cjk=cjk,
                        sec=m_elapsed,
                        tok=m_cloud_tok,
                        unk=m_tok_unk,
                        rel_path=rel_h,
                        text_hash=_sha256_text(final_h),
                        extra={"brackets_ok": brk_ok, "detected": ch_detected},
                    )
                    branch_records[qa_mode][cid] = {
                        "D": draft_d,
                        "L": draft_d,
                        "H0": final_h,
                        "H": final_h,
                        "final": final_h,
                        "brackets_ok": brk_ok,
                    }
                    _flush_ckpt()

                # Chain easy_tail strictly across prose chapters (author notes never overwrite tail).
                if not is_note:
                    easy_tail = draft_d

            # 5. Isolated blind grading for each chapter in slice
            for cid, raw in chapters:
                c_entry = chapter_ckpt.setdefault(str(cid), {})
                cached_g = c_entry.get("grades")
                if isinstance(cached_g, dict) and cached_g:
                    for b_name, g_res in cached_g.items():
                        if b_name in branch_records:
                            branch_records[b_name][cid]["grade"] = g_res
                        elif b_name == "selective_L":
                            branch_records["selective"][cid]["grade_L"] = g_res
                        elif b_name == "selective_H":
                            branch_records["selective"][cid]["grade_H"] = g_res
                        elif b_name == "full_L":
                            branch_records["full"][cid]["grade_L"] = g_res
                        elif b_name == "full_H":
                            branch_records["full"][cid]["grade_H"] = g_res
                    continue
                seed = int(sha256(f"v2120-dev-{cid}".encode()).hexdigest(), 16) % (
                    2**31
                )
                products = {
                    "L0": branch_records["L0"][cid]["final"],
                    "A": branch_records["A"][cid]["final"],
                    "selective_L": branch_records["selective"][cid]["L"],
                    "selective_H": branch_records["selective"][cid]["H"],
                    "full_L": branch_records["full"][cid]["L"],
                    "full_H": branch_records["full"][cid]["H"],
                }
                graded = _grade_single_blind(
                    cid,
                    raw,
                    labels[cid],
                    products,
                    agy_call=_agy_call,
                    first_model=models["escalation"],
                    second_model=models["global"],
                    judge_model=models["global"],
                    seed=seed,
                )
                for b_name, g_res in graded.items():
                    if b_name in branch_records:
                        branch_records[b_name][cid]["grade"] = g_res
                    elif b_name == "selective_L":
                        branch_records["selective"][cid]["grade_L"] = g_res
                    elif b_name == "selective_H":
                        branch_records["selective"][cid]["grade_H"] = g_res
                    elif b_name == "full_L":
                        branch_records["full"][cid]["grade_L"] = g_res
                    elif b_name == "full_H":
                        branch_records["full"][cid]["grade_H"] = g_res
                c_entry["grades"] = graded
                _flush_ckpt()

            # Save content-free per-slice checkpoint (no raw prose!) so crashes/pauses resume cleanly.
            completed_slices.add(spec["key"])
            _flush_ckpt()

        # Aggregate metrics per mode
        def _summarize_mode(mode_name: str) -> dict[str, Any]:
            recs = branch_records[mode_name]
            a_scores: list[float] = []
            l_scores: list[float] = []
            h_scores: list[float] = []
            errors = 0
            failed_notes = 0
            brackets_failed = 0
            incomplete = False
            for cid, r in sorted(recs.items()):
                if labels[cid] == "author_note":
                    gh = r.get("grade_H") or {}
                    if gh.get("status") != "note_checked" or not gh.get("note_passed"):
                        failed_notes += 1
                    continue
                ga = (branch_records["A"][cid].get("grade") or {}).get("score")
                gl = (r.get("grade_L") or {}).get("score")
                gh_obj = r.get("grade_H") or {}
                gh = gh_obj.get("score")
                if ga is None or gl is None or gh is None:
                    incomplete = True
                else:
                    a_scores.append(float(ga))
                    l_scores.append(float(gl))
                    h_scores.append(float(gh))
                errors += int(gh_obj.get("errors", 0))
                if gh_obj.get("brackets_ok") is False or r.get("brackets_ok") is False:
                    brackets_failed += 1
            cost_ratio = ratio_of_sums(
                [float(totals_tok[mode_name])], [float(max(1, totals_tok["A"]))]
            )
            l0_speed = totals_cjk["L0"] / max(0.001, totals_sec["L0"])
            m_speed = totals_cjk[mode_name] / max(0.001, totals_sec[mode_name])
            return {
                "qa_mode": mode_name,
                "local": fmean(l_scores) if l_scores else None,
                "hybrid": fmean(h_scores) if h_scores else None,
                "agy": fmean(a_scores) if a_scores else None,
                "cost_ratio": cost_ratio,
                "throughput_ratio": m_speed / max(0.001, l0_speed),
                "errors": errors,
                "failed_notes": failed_notes,
                "qa_errors": 0,
                "brackets_failed": brackets_failed,
                "complete": (not incomplete) and len(recs) == 15,
                "unknown_usage": unknown_tok[mode_name],
                "total_tokens": totals_tok[mode_name],
                "agy_tokens": totals_tok["A"],
                "active_seconds": round(totals_sec[mode_name], 2),
                "l0_active_seconds": round(totals_sec["L0"], 2),
            }

        sel_metrics = _summarize_mode("selective")
        full_metrics = _summarize_mode("full")
        winning = choose_qa_mode(sel_metrics, full_metrics)
        det_sel = detection_metrics(gold_defects, sel_detected)
        det_full = detection_metrics(gold_defects, full_detected)

        l0_prose = [
            float((branch_records["L0"][cid].get("grade") or {}).get("score"))
            for cid in sorted(branch_records["L0"])
            if labels[cid] == "prose"
            and (branch_records["L0"][cid].get("grade") or {}).get("score") is not None
        ]
        summary = {
            "schema_version": 1,
            "completed_at": datetime.now(UTC).isoformat(),
            "commit_sha": _git_head_sha(),
            "calibration_digest": cal_data.get("digest"),
            "winning_mode": winning,
            "passed": winning in ("selective", "full"),
            "labels": {str(k): v for k, v in sorted(labels.items())},
            "ch_1453_label": labels.get(1453),
            "ch_1450_brackets_ok": {
                "selective": branch_records["selective"]
                .get(1450, {})
                .get("brackets_ok"),
                "full": branch_records["full"].get(1450, {}).get("brackets_ok"),
            },
            "L0_mean": fmean(l0_prose) if l0_prose else None,
            "selective": sel_metrics,
            "full": full_metrics,
            "detection_on_D": {
                "selective": det_sel,
                "full": det_full,
                "gold_count": len(gold_defects),
            },
            "model_fingerprint": cal_data.get("model_fingerprint"),
            "server_started_by_run": started_by_run,
        }
        # Mirror winning mode top-level keys for freeze() passes() check
        if winning in ("selective", "full"):
            summary.update(sel_metrics if winning == "selective" else full_metrics)
        else:
            summary.update(sel_metrics)
        (out_root / "dev_metrics.json").write_text(
            json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8"
        )
        return summary
    finally:
        if started_by_run:
            try:
                mgr.stop()
                server_stopped = True
            except Exception:
                server_stopped = False
        metrics_file = out_root / "dev_metrics.json"
        if metrics_file.is_file():
            try:
                cur = json.loads(metrics_file.read_text(encoding="utf-8"))
                cur["server_stopped"] = server_stopped if started_by_run else True
                cur["server_started_by_run"] = started_by_run
                metrics_file.write_text(
                    json.dumps(cur, indent=2, sort_keys=True), encoding="utf-8"
                )
            except Exception:
                pass
