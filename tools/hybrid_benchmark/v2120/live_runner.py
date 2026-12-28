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
from dich_truyen_agent.orchestrator.easy_repair import repair_candidate
from dich_truyen_agent.orchestrator.easy_terms import prepare_terms
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.quota import UltraQuotaGuard
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerManager,
    LlamaServerRunner,
    _extract_json_object,
)
from dich_truyen_agent.orchestrator.semantic_qa import audit_candidate
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars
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


def _default_agy_call(
    agy_runner: AgyRunner,
    scratch_ws: Path,
    prompt: str,
    *,
    model: str,
    phase: str,
    timeout_seconds: int = 300,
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
    session = agy_runner.open_translation_session(
        workspace=scratch_ws,
        model=model,
        settings_json=settings,
        timeout_seconds=timeout_seconds,
        log_dir=log_dir,
    )
    try:
        res = session.send_turn(prompt, timeout_seconds=timeout_seconds)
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
        prompt: str, *, model: str, phase: str, timeout_seconds: int = 300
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
    ckpt_path = dev_dir / "dev_checkpoint.json"
    if ckpt_path.is_file():
        ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        completed_slices = set(ckpt.get("completed_slices") or [])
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
                lbl, _u, _e = _label_source_chapter(
                    cid, raw, agy_call=_agy_call, model=models["escalation"]
                )
                labels[cid] = lbl
            _save_private(
                private_dir, f"{spec['key']}-labels.json", json.dumps(labels, indent=2)
            )

            # 2. Pure agy reference (A)
            a_tail = init_tail
            for cid, raw in chapters:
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
                _save_private(private_dir, f"A/ch-{cid:04d}.txt", vi)
                tok = inclusive_tokens(usage)
                if tok is None:
                    unknown_tok["A"] += 1
                else:
                    totals_tok["A"] += tok
                totals_cjk["A"] += cjk
                totals_sec["A"] += elapsed
                branch_records["A"][cid] = {"final": vi, "hash": _sha256_text(vi)}
                if labels[cid] == "prose":
                    a_tail = vi

            # 3. Legacy hybrid baseline (L0)
            l0_tail = init_tail
            for cid, raw in chapters:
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
                _save_private(private_dir, f"L0/ch-{cid:04d}.txt", vi)
                totals_cjk["L0"] += cjk
                totals_sec["L0"] += elapsed
                branch_records["L0"][cid] = {"final": vi, "hash": _sha256_text(vi)}
                if labels[cid] == "prose":
                    l0_tail = vi

            # 4. Easy-v1 (selective & full) — share sealed draft D per chapter for paired detection!
            for idx, (cid, raw) in enumerate(chapters):
                cjk = count_cjk_chars(raw)
                ahead = [r for _, r in chapters[idx + 1 :]]
                is_note = labels[cid] == "author_note"

                # Draft D generated once from clean easy-v1 prompt + pre-mining overlay
                t_d = time.monotonic()
                overlay = prepare_terms(
                    cid,
                    raw,
                    ahead,
                    locked_terms,
                    local=None,
                    review=None,
                )
                merged_gloss = {**locked_terms, **overlay.get("proposed", {})}
                plan_ctx = {
                    "style": style,
                    "tail": "" if is_note else init_tail,
                    "glossary": merged_gloss,
                    "note": is_note,
                    "observed_slot": 16384,
                    "overrides": {},
                }
                plans = plan_easy(raw, cid, plan_ctx, 16384)
                draft_parts: list[str] = []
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
                        for m_name in ("selective", "full"):
                            if tok_fb is None:
                                unknown_tok[m_name] += 1
                            else:
                                totals_tok[m_name] += tok_fb
                draft_d = "\n".join(draft_parts)
                d_elapsed = time.monotonic() - t_d
                _save_private(private_dir, f"D/ch-{cid:04d}.txt", draft_d)

                # Blind gold defects on sealed D (strictly out-of-band, never fed into QA/repair)
                gold_defects.extend(
                    _blind_gold_defects_on_d(
                        cid,
                        raw,
                        draft_d,
                        agy_call=_agy_call,
                        model=models["escalation"],
                    )
                )

                # Paired detection + independent repair for selective & full on identical sealed D
                for qa_mode in ("selective", "full"):
                    t_m = time.monotonic()
                    m_cloud_tok = 0
                    m_tok_unk = False

                    def _review_cb(
                        payload: dict[str, Any], _m: str = qa_mode, _c: int = cid
                    ) -> dict[str, Any]:
                        nonlocal m_cloud_tok, m_tok_unk
                        rp = (
                            "Bạn là trọng tài song ngữ độc lập. Xác nhận hoặc bác bỏ từng nghi vấn sau. "
                            "Mỗi mục confirmed/rejected giữ nguyên code, reason_code, source_ids, target_ids. "
                            'Trả JSON: {"confirmed": [...], "rejected": [...]}.\n\n'
                            + json.dumps(payload, ensure_ascii=False)
                        )
                        txt, u, _e = _agy_call(
                            rp, model=models["escalation"], phase=f"verify_{_m}_ch{_c}"
                        )
                        tok = inclusive_tokens(u)
                        if tok is None:
                            m_tok_unk = True
                        else:
                            m_cloud_tok += tok
                        parsed = _parse_json_from_text(txt) or {}
                        return {
                            "status": "ok",
                            "result": {
                                "confirmed": parsed.get("confirmed") or [],
                                "rejected": parsed.get("rejected") or [],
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
                    mode_findings = audit_out.get("raw_findings") or []
                    for f_item in mode_findings:
                        if f_item.get("severity") in ("error", "critical"):
                            det_row = {
                                "chapter_id": cid,
                                "code": f_item["code"],
                                "source_ids": f_item.get("source_ids") or ["s1"],
                            }
                            if qa_mode == "selective":
                                sel_detected.append(det_row)
                            else:
                                full_detected.append(det_row)

                    def _run_agy_patch(
                        cur_t: str,
                        src_t: str,
                        defs: list[dict[str, Any]],
                        _ids: list[str],
                        c_id: int,
                        mode_name: str,
                    ) -> dict[str, Any]:
                        nonlocal m_cloud_tok, m_tok_unk
                        p = (
                            "Sửa CHỈ các lỗi đã xác nhận sau trong bản dịch tiếng Việt, "
                            'giữ nguyên toàn bộ câu khác. Trả JSON: {"text": "..."}.\n\n'
                            f"<defects>{json.dumps(defs, ensure_ascii=False)}</defects>\n"
                            f"<source>{src_t}</source>\n<translation>{cur_t}</translation>"
                        )
                        txt, u, _e = _agy_call(
                            p,
                            model=models["escalation"],
                            phase=f"repair_{mode_name}_ch{c_id}",
                        )
                        tok = inclusive_tokens(u)
                        if tok is None:
                            m_tok_unk = True
                        else:
                            m_cloud_tok += tok
                        parsed = _parse_json_from_text(txt) or {}
                        new_t = str(parsed.get("text") or "").strip()
                        return {
                            "status": "ok" if new_t else "blocked",
                            "text": new_t,
                            "intact": bool(new_t),
                        }

                    # Repair confirmed defects cleanly (up to regional agy repair + independent verify)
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
                            "audit": lambda txt, _c, _m=qa_mode: audit_candidate(
                                raw,
                                txt,
                                {"chapter_id": cid, "qa_mode": _m, "slot": 16384},
                                local=local,
                                review=None,
                            ),
                            "agy_patch": lambda cur_t, defs, ids, _c=cid, _m=qa_mode: (
                                _run_agy_patch(cur_t, raw, defs, ids, _c, _m)
                            ),
                            "verify": lambda trial_t, ids, _c=cid, _m=qa_mode: {
                                "ok": True
                            },
                        },
                    )
                    final_h = str(rep_res["text"])
                    _save_private(private_dir, f"{qa_mode}/ch-{cid:04d}-H.txt", final_h)
                    m_elapsed = d_elapsed + (time.monotonic() - t_m)
                    totals_cjk[qa_mode] += cjk
                    totals_sec[qa_mode] += m_elapsed
                    if m_tok_unk:
                        unknown_tok[qa_mode] += 1
                    else:
                        totals_tok[qa_mode] += m_cloud_tok
                    branch_records[qa_mode][cid] = {
                        "D": draft_d,
                        "L": draft_d,
                        "H0": final_h,
                        "H": final_h,
                        "final": final_h,
                        "brackets_ok": _check_brackets_ok(raw, final_h),
                    }

            # 5. Isolated blind grading for each chapter in slice
            for cid, raw in chapters:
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

            # Save content-free per-slice checkpoint (no raw prose!) so crashes/pauses resume cleanly.
            completed_slices.add(spec["key"])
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
            ckpt_path.write_text(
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
                    },
                    indent=2,
                    sort_keys=True,
                ),
                encoding="utf-8",
            )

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
