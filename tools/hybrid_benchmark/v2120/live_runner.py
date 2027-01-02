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
import shutil
from statistics import fmean
import subprocess
import tempfile
import time
from typing import Any
from uuid import uuid4

import yaml

from dich_truyen_agent.checkpoints import approve_checkpoint
from dich_truyen_agent.models import ApprovalScope, CheckpointType, CrawlReport
from dich_truyen_agent.orchestrator.difficulty import classify
from dich_truyen_agent.orchestrator.difficulty_features import (
    extract_windows,
    read_allowed_chapters,
)
from dich_truyen_agent.orchestrator.easy_pipeline import _clean_continuation_piece
from dich_truyen_agent.orchestrator.easy_prompt import (
    EASY_SAMPLING,
    is_runtime_author_note,
    plan_easy,
    render_easy_span,
)
from dich_truyen_agent.orchestrator.easy_terms import prepare_terms
from dich_truyen_agent.orchestrator.final_qa import (
    DEFAULT_QA_BATCH_MAX_CHAPTERS,
    DEFAULT_QA_BATCH_MAX_CJK,
    SEVERE_DEFECT_CODES,
    batch_easy_chapters_for_qa,
    format_interleaved_bilingual_chapter,
    validate_bilingual_patch,
)
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
from dich_truyen_agent.orchestrator.qa_alignment import (
    _parse_paragraphs,
    dedup_leading_chapter_headers,
)
from dich_truyen_agent.orchestrator.quota import UltraQuotaGuard
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerManager,
    LlamaServerRunner,
    _extract_json_object,
)
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars
from dich_truyen_agent.storage import atomic_write_text, atomic_write_yaml, sha256_file
from dich_truyen_agent.text_norm import normalize_cjk_punctuation
from tools.hybrid_benchmark.score import NOTE_CHECKS
from tools.hybrid_benchmark.v2120.detection import detection_metrics
from tools.hybrid_benchmark.v2120.evidence import digest, inclusive_tokens
from tools.hybrid_benchmark.v2120.grading import needs_judge, rate
from tools.hybrid_benchmark.v2120.lifecycle import require_open
from tools.hybrid_benchmark.v2120.manifest import (
    GOU_ZAI,
    SEALED_CONTINUOUS_RANGE,
    authorize_read,
    excluded_chapters_for_book,
    suite,
)
from tools.hybrid_benchmark.v2120.score import (
    choose_qa_mode,
    ratio_of_sums,
    release_decision,
)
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
        explicit_engine="hybrid",
        explicit_quality_profile="legacy",
        env_file=env_file,
    )
    return {
        "base_url": hybrid_cfg["llama_url"],
        "llama_bin": hybrid_cfg["llama_bin"],
        "llama_model": hybrid_cfg["llama_model"],
        "llama_mtp_model": hybrid_cfg["llama_mtp_model"],
        "llama_lora": hybrid_cfg["llama_lora"],
        "n_cpu_moe": hybrid_cfg["llama_n_cpu_moe"],
        "hybrid_glossary_mode": hybrid_cfg["hybrid_glossary_mode"],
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
    glossary_text: str = "",
    evidence_sink: Callable[..., None] | None = None,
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
            f"Đây là thông báo/lời tác giả (catalog chapter_id = {cid}). "
            f"Với MỖI text-i trả JSON gồm đủ 7 cờ boolean ({checks_str}) theo đúng định nghĩa sau:\n"
            "- `meaning`: dịch đúng và đủ ý chính của thông báo/lời tác giả.\n"
            "- `numbers`: giữ nguyên chính xác mọi con số, mã số, mốc giờ, ngày tháng trong `<source>` "
            "(chấp nhận cách ghi giờ tự nhiên tương đương như `8:00` hoặc `8 giờ` nếu đúng giờ).\n"
            f"- `title`: có tiêu đề hợp lệ (chấp nhận dòng tiêu đề chuẩn hóa `# Chương {cid}: ...` ở đầu bản dịch).\n"
            "- `scenes`: giữ hợp lý bố cục đoạn/danh sách/phân cảnh của thông báo.\n"
            "- `no_tail`: KHÔNG bị rò rỉ hay kéo theo nội dung truyện/nhân vật/tình tiết của chương trước vào thông báo "
            "(lưu ý: lời chào, tái bút hoặc chữ ký/lời chúc cuối có sẵn trong `<source>` là nội dung hợp lệ của thông báo, KHÔNG phải lỗi `no_tail`).\n"
            "- `no_additions`: không bịa thêm tình tiết truyện hay lời bình ngoài `<source>`.\n"
            "- `complete`: dịch trọn vẹn đến hết `<source>`, không bỏ dở.\n"
            'Chỉ trả JSON: {"ratings": {"text-0": {...}, ...}}.'
        )
    else:
        codes_str = ", ".join(SEVERE_DEFECT_CODES)
        rubric = (
            "Chấm mù bản dịch văn học tiên hiệp Trung-Việt thang 0..10 theo 5 trục: "
            "[ngữ_nghĩa, độ_mượt, giọng_văn, xưng_hô, ngữ_pháp_và_ngoặc]. "
            "Kiểm tra kỹ bảo toàn nội dung trong 【…】 -> […] (brackets_ok=false nếu mất/sai payload). "
            f"Quy chuẩn tiêu đề danh mục: mã chương danh mục (catalog chapter_id) của vị trí này là {cid}, "
            f"nên dòng tiêu đề `# Chương {cid}: ...` ở đầu mỗi bản dịch là ĐÚNG hợp đồng hệ thống kể cả khi dòng `s1` nguyên tác "
            "đánh số chương khác (do tác giả chèn thông báo làm lệch số chương); "
            f"TUYỆT ĐỐI KHÔNG tính sự chênh lệch số thứ tự chương ở dòng tiêu đề `# Chương {cid}: ...` là `number_unit_error`. "
            f"CHỈ đếm `errors` là lỗi NGHIÊM TRỌNG thuộc đúng 7 mã [{codes_str}]; "
            "Với mã `wrong_canonical_name`, đối chiếu theo `<canonical_glossary>` được khóa đầu lát cắt (nếu có), "
            "hoặc bắt lỗi dịch bất nhất cùng một tên riêng trong chương / nhầm tên riêng với danh từ thường; "
            "thuật ngữ mới chưa có trong `<canonical_glossary>` nếu dịch nhất quán và hợp ngữ cảnh thì KHÔNG tính là `wrong_canonical_name`. "
            "TUYỆT ĐỐI KHÔNG tính khác biệt chọn từ phong cách thành lỗi nghiêm trọng. "
            "Bắt buộc `len(findings) == errors`; mỗi mục trong `findings` ghi dạng `[CODE@sK] mô tả ngắn`. "
            'Chỉ trả JSON: {"ratings": {"text-0": {"values": [a,b,c,d,e], "errors": int, '
            '"findings": ["[CODE@sK] ..."], "brackets_ok": true|false}, ...}}.'
        )

    dedup_raw = dedup_leading_chapter_headers(raw)
    numbered_source = "\n".join(
        f"{p['id']}: {p['text']}" for p in _parse_paragraphs(dedup_raw, "s")
    )
    gloss_block = (
        f"<canonical_glossary>\n{glossary_text.strip()}\n</canonical_glossary>\n\n"
        if label != "author_note" and glossary_text and glossary_text.strip()
        else ""
    )
    prompt = (
        f"{rubric}\n\n{gloss_block}<source>\n{numbered_source or dedup_raw}\n</source>\n\n"
        f"<candidates>\n{bundle_json}\n</candidates>"
    )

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
                    err_n = max(0, int(r.get("errors", 0)))
                    raw_findings = [
                        str(x).strip()
                        for x in (r.get("findings") or [])
                        if str(x).strip()
                    ]
                    if len(raw_findings) > err_n:
                        raw_findings = raw_findings[:err_n]
                    out[ok_id] = {
                        "reviewer": reviewer_id,
                        "values": [float(v) for v in vals],
                        "errors": err_n,
                        "findings": raw_findings,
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
        if evidence_sink is not None:
            evidence_sink(
                h,
                r1.get(ok_id),
                r2.get(ok_id),
                (judge_cache or {}).get(ok_id) if resolved.get("adjudicated") else None,
                dict(resolved),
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


def _prepare_orchestrator_branch_clone(slice_clone: Path, branch_ws: Path) -> Path:
    """Create a fresh crawl-approved branch workspace from a prepared slice clone."""
    if branch_ws.exists():
        shutil.rmtree(branch_ws, ignore_errors=True)
    shutil.copytree(slice_clone, branch_ws)
    cat = (
        yaml.safe_load((branch_ws / "chapters.yaml").read_text(encoding="utf-8")) or {}
    )
    cids = sorted(
        int(e["chapter_id"])
        for e in (cat.get("chapters") or [])
        if isinstance(e, dict) and e.get("chapter_id") is not None
    )
    is_mid_book = len(cids) >= 2 and cids[1] > 1
    book_yaml = branch_ws / "book.yaml"
    if book_yaml.is_file():
        bdata = yaml.safe_load(book_yaml.read_text(encoding="utf-8")) or {}
        if isinstance(bdata, dict):
            bdata["scope_managed"] = False
            if is_mid_book and not str(bdata.get("translated_title") or "").strip():
                bdata["translated_title"] = str(
                    bdata.get("title") or bdata.get("book_slug") or "Benchmark Slice"
                )
                if (
                    bdata.get("author")
                    and not str(bdata.get("translated_author") or "").strip()
                ):
                    bdata["translated_author"] = str(bdata["author"])
            book_yaml.write_text(
                yaml.safe_dump(bdata, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
    raw_rels: list[str] = []
    for entry in cat.get("chapters") or []:
        rname = str(entry.get("raw_filename") or "").strip()
        if rname and (branch_ws / "raw" / rname).is_file():
            raw_rels.append(f"raw/{rname}")
    crawl_rep = CrawlReport(
        schema_version=1,
        discovered_count=len(raw_rels),
        selected_count=len(raw_rels),
        completed_count=len(raw_rels),
        failed_count=0,
        max_chapters=0,
        scope=ApprovalScope.FULL,
        active_profile_source="benchmark_slice",
        blockers=[],
        warnings=[],
        chapter_lengths={},
        suspicious_residue_findings={},
        excerpts={},
    )
    atomic_write_yaml(branch_ws / "reports" / "crawl.yaml", crawl_rep)
    approve_checkpoint(
        branch_ws,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["reports/crawl.yaml", "chapters.yaml", *raw_rels],
    )
    return branch_ws


def _prune_predecessor_for_slice_qa(branch_ws: Path, predecessor_cid: int) -> None:
    """Drop predecessor metadata after translate so BookOrchestrator(start_at='qa') audits only slice chapters."""
    cat_path = branch_ws / "chapters.yaml"
    st_path = branch_ws / "state.yaml"
    cat = yaml.safe_load(cat_path.read_text(encoding="utf-8")) or {}
    st = yaml.safe_load(st_path.read_text(encoding="utf-8")) or {}
    cat["chapters"] = [
        e
        for e in (cat.get("chapters") or [])
        if int(e.get("chapter_id", -1)) != int(predecessor_cid)
    ]
    st["chapters"] = [
        e
        for e in (st.get("chapters") or [])
        if int(e.get("chapter_id", -1)) != int(predecessor_cid)
    ]
    cat_path.write_text(
        yaml.safe_dump(cat, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    st_path.write_text(
        yaml.safe_dump(st, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    raw_rels = [
        f"raw/{str(e['raw_filename']).strip()}"
        for e in cat["chapters"]
        if str(e.get("raw_filename") or "").strip()
        and (branch_ws / "raw" / str(e["raw_filename"]).strip()).is_file()
    ]
    approve_checkpoint(
        branch_ws,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["reports/crawl.yaml", "chapters.yaml", *raw_rels],
    )


def _parse_iso_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _enforce_benchmark_quota(guard: Any, model: str) -> None:
    """Enforce UltraQuotaGuard via _check_quota (probe + evaluate)."""
    if guard is None:
        return
    from dich_truyen_agent.orchestrator.quality_agent import _check_quota

    while True:
        q_block = _check_quota(guard, model, auto_wait_5h=True)
        if q_block is None:
            return
        if q_block.get("status") == "quota_wait_5h":
            reset_dt = _parse_iso_dt(q_block.get("reset_time"))
            if reset_dt is not None:
                wait_s = max(5.0, (reset_dt - datetime.now(UTC)).total_seconds() + 5.0)
                time.sleep(min(wait_s, 18_000.0))
                continue
        raise RuntimeError(
            f"quota_paused:{q_block.get('error_code') or q_block.get('status')}:{q_block.get('reason')}"
        )


def _read_orchestrator_run_telemetry(
    branch_ws: Path, run_id: str, *, wall_fallback: float
) -> tuple[int, int, float]:
    """Return (inclusive_agy_tokens, unknown_usage_count, active_wall_seconds) from run_summary.json."""
    summary_path = branch_ws / "reports" / "runs" / run_id / "run_summary.json"
    if not summary_path.is_file():
        return 0, 1, wall_fallback
    data = json.loads(summary_path.read_text(encoding="utf-8"))
    invs = data.get("invocations") or []
    agy_tok = 0
    unk = 0
    saw_agy = False
    for inv in invs:
        if not isinstance(inv, dict):
            continue
        if inv.get("backend") == "llama_server":
            continue
        saw_agy = True
        tok = inclusive_tokens(inv.get("usage"))
        if tok is None:
            unk += 1
        else:
            agy_tok += tok
    if not saw_agy:
        tu = data.get("total_usage")
        if isinstance(tu, dict) and any(
            isinstance(tu.get(k), int) and tu.get(k, 0) > 0
            for k in ("input_tokens", "cache_read_tokens", "output_tokens")
        ):
            tok = inclusive_tokens(tu)
            if tok is not None:
                agy_tok = tok

    quota_wait_s = 0.0
    for ev in data.get("quota_wait_events") or []:
        if not isinstance(ev, dict):
            continue
        wait_v = ev.get("actual_seconds")
        if not isinstance(wait_v, (int, float)):
            wait_v = ev.get("wait_seconds")
        if isinstance(wait_v, (int, float)) and wait_v > 0:
            quota_wait_s += float(wait_v)

    started_dt = _parse_iso_dt(data.get("started_at"))
    finished_dt = _parse_iso_dt(data.get("finished_at"))
    if started_dt is not None and finished_dt is not None and finished_dt >= started_dt:
        raw_wall = (finished_dt - started_dt).total_seconds()
    else:
        raw_wall = float(wall_fallback)
    active_s = max(0.001, raw_wall - quota_wait_s)
    return agy_tok, unk, active_s


def _load_branch_translations(branch_ws: Path, cids: list[int]) -> dict[int, str]:
    cat = (
        yaml.safe_load((branch_ws / "chapters.yaml").read_text(encoding="utf-8")) or {}
    )
    by_id = {int(r["chapter_id"]): r for r in (cat.get("chapters") or [])}
    out: dict[int, str] = {}
    for cid in cids:
        tname = str(by_id[cid]["translation_filename"])
        out[cid] = (branch_ws / "translations" / tname).read_text(encoding="utf-8")
    return out


def _load_single_pass_easy_texts(
    branch_ws: Path,
    run_id: str,
    cids: list[int],
    labels: dict[int, str],
) -> tuple[dict[int, str], dict[int, str]]:
    """Load pre-QA (L) and post-QA (H) chapter texts from a single-pass easy run.

    For non-note chapters, verifies ``reports/runs/<run_id>/pre_qa_snapshots/ch-<cid:04d>.txt``
    against ``reports/easy-provenance.json[str(cid)]["promoted_sha256"]``. Falls back
    to ``translations/`` when ``is_note`` is ``True`` (provenance or label) or when the
    snapshot file is missing.
    """
    h_texts = _load_branch_translations(branch_ws, cids)
    prov_path = branch_ws / "reports" / "easy-provenance.json"
    prov: dict[str, Any] = {}
    if prov_path.is_file():
        loaded = json.loads(prov_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            prov = loaded
    snap_dir = branch_ws / "reports" / "runs" / run_id / "pre_qa_snapshots"
    l_texts: dict[int, str] = {}
    for cid in cids:
        entry = prov.get(str(cid))
        entry_dict = entry if isinstance(entry, dict) else {}
        is_note = bool(
            entry_dict.get("is_note") is True or labels.get(cid) == "author_note"
        )
        snap_path = snap_dir / f"ch-{cid:04d}.txt"
        if is_note or not snap_path.is_file():
            l_texts[cid] = h_texts[cid]
            continue
        snap_text = snap_path.read_text(encoding="utf-8")
        expected_sha = str(entry_dict.get("promoted_sha256") or "")
        if expected_sha and _sha256_text(snap_text) != expected_sha:
            raise ValueError(
                f"pre_qa_snapshot sha256 mismatch for ch.{cid} in run {run_id}"
            )
        l_texts[cid] = snap_text
    return l_texts, h_texts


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
    reuse_baselines: bool = False,
    refresh_l0: bool = False,
    suite_name: str = "v2120",
    reuse_baselines_from: Path | None = None,
) -> dict[str, Any]:
    """Run the 15-chapter dev acceptance suite on real GPU/agy with strict ownership cleanup."""
    easy_revision = "easy-v2" if suite_name in ("v2130", "v2131") else "easy-v1"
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
        _enforce_benchmark_quota(guard, model)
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

    dev_specs = [s for s in suite(suite_name) if s["key"] in _DEV_SLICE_KEYS]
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
    if reuse_baselines_from is not None and not ckpt_path.is_file():
        src_dev = Path(reuse_baselines_from) / "dev"
        src_ckpt = src_dev / "dev_checkpoint.json"
        if not src_ckpt.is_file():
            raise ValueError(
                f"missing source dev_checkpoint.json for reuse_baselines_from: {src_ckpt}"
            )
        cat_cache: dict[str, dict[int, dict[str, Any]]] = {}
        st_cache: dict[str, dict[int, dict[str, Any]]] = {}
        for spec in dev_specs:
            bname = str(spec["book"])
            bdir = Path(books) / bname
            if bname not in cat_cache:
                c_raw = (
                    yaml.safe_load((bdir / "chapters.yaml").read_text(encoding="utf-8"))
                    or {}
                )
                s_raw = (
                    yaml.safe_load((bdir / "state.yaml").read_text(encoding="utf-8"))
                    or {}
                )
                cat_cache[bname] = {
                    int(r["chapter_id"]): r for r in (c_raw.get("chapters") or [])
                }
                st_cache[bname] = {
                    int(r["chapter_id"]): r for r in (s_raw.get("chapters") or [])
                }
            for cid in range(int(spec["start"]), int(spec["end"]) + 1):
                c_row = cat_cache[bname].get(cid)
                s_row = st_cache[bname].get(cid)
                if not c_row or not s_row:
                    raise ValueError(
                        f"missing chapter {cid} metadata for reuse verification in {bname}"
                    )
                raw_file = bdir / "raw" / str(c_row["raw_filename"])
                if not raw_file.is_file():
                    raise ValueError(
                        f"missing raw file for reuse verification: {raw_file.name}"
                    )
                expected_sha = str((s_row.get("raw") or {}).get("sha256") or "")
                actual_sha = sha256_file(raw_file)
                if not expected_sha or actual_sha != expected_sha:
                    raise ValueError(
                        f"raw sha256 mismatch for {bname} ch.{cid} during cross-root baseline reuse"
                    )
        shutil.copy2(src_ckpt, ckpt_path)
        for spec in dev_specs:
            lbl_src = src_dev / "private" / f"{spec['key']}-labels.json"
            if lbl_src.is_file():
                shutil.copy2(lbl_src, private_dir / lbl_src.name)
        for sub in ("A", "L0"):
            src_sub = src_dev / "private" / sub
            dst_sub = private_dir / sub
            if src_sub.is_dir():
                if dst_sub.exists():
                    shutil.rmtree(dst_sub, ignore_errors=True)
                shutil.copytree(src_sub, dst_sub)
        reuse_baselines = True
    if ckpt_path.is_file():
        ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        labels.update({int(k): v for k, v in (ckpt.get("labels") or {}).items()})
        if reuse_baselines:
            kept_bases = ("A",) if refresh_l0 else ("A", "L0")
            raw_chapters = dict(ckpt.get("chapters") or {})
            for cid_s, c_obj in raw_chapters.items():
                if not isinstance(c_obj, dict):
                    continue
                kept: dict[str, Any] = {}
                if "label" in c_obj:
                    kept["label"] = c_obj["label"]
                for base_b in kept_bases:
                    meta = c_obj.get(base_b)
                    if _load_verified_private(private_dir, meta) is not None:
                        kept[base_b] = dict(meta)
                        totals_cjk[base_b] += int(meta.get("cjk", 0))
                        totals_sec[base_b] += float(meta.get("sec", 0.0))
                        totals_tok[base_b] += int(meta.get("tok", 0))
                        unknown_tok[base_b] += int(meta.get("unk", 0))
                if kept:
                    chapter_ckpt[str(cid_s)] = kept
            stale_private = (
                ("L0", "D", "selective", "full")
                if refresh_l0
                else ("D", "selective", "full")
            )
            for stale_rel in stale_private:
                stale_dir = private_dir / stale_rel
                if stale_dir.exists():
                    shutil.rmtree(stale_dir, ignore_errors=True)
            for spec in dev_specs:
                stale_branches = (
                    ("branch-L0", "branch-easy") if refresh_l0 else ("branch-easy",)
                )
                for br_name in stale_branches:
                    stale_br = clones_dir / spec["key"] / br_name
                    if stale_br.exists():
                        shutil.rmtree(stale_br, ignore_errors=True)
        else:
            completed_slices = set(ckpt.get("completed_slices") or [])
            chapter_ckpt = dict(ckpt.get("chapters") or {})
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
                    rec = dict(g_obj)
                    c_meta = (chapter_ckpt.get(str(cid_s)) or {}).get(b_name)
                    if isinstance(c_meta, dict):
                        if "qa_errors" in c_meta:
                            rec.setdefault("qa_errors", int(c_meta["qa_errors"]))
                        if "brackets_ok" in c_meta:
                            rec.setdefault("brackets_ok", bool(c_meta["brackets_ok"]))
                    branch_records[b_name][int(cid_s)] = rec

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

            slice_cids = [cid for cid, _ in chapters]
            use_orchestrator = agy_call_override is None and llama_runner is None

            # 2. Pure agy reference (A)
            all_a_cached = all(
                _load_verified_private(
                    private_dir, chapter_ckpt.get(str(cid), {}).get("A")
                )
                is not None
                for cid in slice_cids
            )
            if use_orchestrator and not all_a_cached:
                branch_a = _prepare_orchestrator_branch_clone(
                    clone, clones_dir / spec["key"] / "branch-A"
                )
                run_id_a = str(uuid4())
                t0_a = time.monotonic()
                out_a = BookOrchestrator().start(
                    OrchestratorConfig(
                        run_id=run_id_a,
                        workspace_root=branch_a,
                        engine="agy",
                        requested_engine="agy",
                        effective_engine="agy",
                        seed_chapters=0,
                        start_at="translate",
                        stop_after="translate",
                        global_model=models["global"],
                        translation_model=models["translation"],
                        escalation_model=models["escalation"],
                        llama_autostart=False,
                    )
                )
                wall_a = time.monotonic() - t0_a
                if out_a.status != "completed":
                    raise RuntimeError(
                        f"BookOrchestrator branch A failed on {spec['key']}: {out_a.status} ({out_a.error_message})"
                    )
                tok_a, unk_a, sec_a = _read_orchestrator_run_telemetry(
                    branch_a, run_id_a, wall_fallback=wall_a
                )
                a_texts = _load_branch_translations(branch_a, slice_cids)
                for idx_c, (cid, raw) in enumerate(chapters):
                    vi = a_texts[cid]
                    rel_a = f"A/ch-{cid:04d}.txt"
                    _save_private(private_dir, rel_a, vi)
                    _record_branch_totals(
                        cid,
                        "A",
                        cjk=count_cjk_chars(raw),
                        sec=sec_a if idx_c == 0 else 0.0,
                        tok=tok_a if idx_c == 0 else 0,
                        unk=unk_a if idx_c == 0 else 0,
                        rel_path=rel_a,
                        text_hash=_sha256_text(vi),
                    )
                    branch_records["A"][cid] = {"final": vi, "hash": _sha256_text(vi)}
                _flush_ckpt()
            else:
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
                        + f"<source>\n{dedup_leading_chapter_headers(raw)}\n</source>"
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
            all_l0_cached = all(
                _load_verified_private(
                    private_dir, chapter_ckpt.get(str(cid), {}).get("L0")
                )
                is not None
                for cid in slice_cids
            )
            if use_orchestrator and not all_l0_cached:
                branch_l0 = _prepare_orchestrator_branch_clone(
                    clone, clones_dir / spec["key"] / "branch-L0"
                )
                run_id_l0 = str(uuid4())
                t0_l0 = time.monotonic()
                out_l0 = BookOrchestrator().start(
                    OrchestratorConfig(
                        run_id=run_id_l0,
                        workspace_root=branch_l0,
                        engine="hybrid",
                        requested_engine="hybrid",
                        effective_engine="hybrid",
                        hybrid_quality_profile="legacy",
                        hybrid_quality_revision="legacy-v2112",
                        hybrid_glossary_mode=llama_cfg["hybrid_glossary_mode"],
                        seed_chapters=0,
                        start_at="translate",
                        stop_after="translate",
                        global_model=models["global"],
                        translation_model=models["translation"],
                        escalation_model=models["escalation"],
                        llama_url=llama_cfg["base_url"],
                        llama_model=llama_cfg["llama_model"],
                        llama_autostart=False,
                    )
                )
                wall_l0 = time.monotonic() - t0_l0
                if out_l0.status != "completed":
                    raise RuntimeError(
                        f"BookOrchestrator branch L0 failed on {spec['key']}: {out_l0.status} ({out_l0.error_message})"
                    )
                tok_l0, unk_l0, sec_l0 = _read_orchestrator_run_telemetry(
                    branch_l0, run_id_l0, wall_fallback=wall_l0
                )
                l0_texts = _load_branch_translations(branch_l0, slice_cids)
                for idx_c, (cid, raw) in enumerate(chapters):
                    vi = l0_texts[cid]
                    rel_l0 = f"L0/ch-{cid:04d}.txt"
                    _save_private(private_dir, rel_l0, vi)
                    _record_branch_totals(
                        cid,
                        "L0",
                        cjk=count_cjk_chars(raw),
                        sec=sec_l0 if idx_c == 0 else 0.0,
                        tok=tok_l0 if idx_c == 0 else 0,
                        unk=unk_l0 if idx_c == 0 else 0,
                        rel_path=rel_l0,
                        text_hash=_sha256_text(vi),
                    )
                    branch_records["L0"][cid] = {"final": vi, "hash": _sha256_text(vi)}
                _flush_ckpt()
            else:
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
                    vi = normalize_cjk_punctuation(res.content)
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

            # 4. Unified Easy-v1 (L = H0 after local translate + CPU checks; H after batched agy final_qa)
            all_easy_cached = all(
                _load_verified_private(
                    private_dir, chapter_ckpt.get(str(cid), {}).get("D")
                )
                is not None
                and _load_verified_private(
                    private_dir, chapter_ckpt.get(str(cid), {}).get("selective")
                )
                is not None
                for cid in slice_cids
            )
            if use_orchestrator and not all_easy_cached:
                branch_e = _prepare_orchestrator_branch_clone(
                    clone, clones_dir / spec["key"] / "branch-easy"
                )
                if suite_name == "v2131":
                    run_id_e = str(uuid4())
                    t0_e = time.monotonic()
                    out_e = BookOrchestrator().start(
                        OrchestratorConfig(
                            run_id=run_id_e,
                            workspace_root=branch_e,
                            engine="hybrid",
                            requested_engine="hybrid",
                            effective_engine="hybrid",
                            hybrid_quality_profile="easy",
                            hybrid_quality_revision=easy_revision,
                            hybrid_glossary_mode="local",
                            qa_repair="auto",
                            auto_approve=True,
                            seed_chapters=0,
                            start_at="translate",
                            stop_after="qa",
                            global_model=models["global"],
                            translation_model=models["translation"],
                            escalation_model=models["escalation"],
                            llama_url=llama_cfg["base_url"],
                            llama_model=llama_cfg["llama_model"],
                            llama_autostart=False,
                        )
                    )
                    wall_e = time.monotonic() - t0_e
                    _ok_paused = (
                        out_e.status == "paused"
                        and out_e.pending_approval == "qa_approval"
                        and not out_e.error_code
                    )
                    if (
                        out_e.status != "completed"
                        and not _ok_paused
                        and not (
                            out_e.status == "blocked"
                            and out_e.error_code == "needs_repair"
                        )
                    ):
                        raise RuntimeError(
                            f"BookOrchestrator easy translate+qa failed on {spec['key']}: {out_e.status} ({out_e.error_message})"
                        )
                    l_texts, h_texts = _load_single_pass_easy_texts(
                        branch_e, run_id_e, slice_cids, labels
                    )
                    for cid in slice_cids:
                        rel_d = f"D/ch-{cid:04d}.txt"
                        _save_private(private_dir, rel_d, l_texts[cid])
                        chapter_ckpt.setdefault(str(cid), {})["D"] = {
                            "path": rel_d,
                            "hash": _sha256_text(l_texts[cid]),
                            "sec": 0.0,
                            "preroute_tok": 0,
                            "preroute_unk": 0,
                        }
                    _flush_ckpt()
                    qa_err_count = 0
                    qa_rep_p = branch_e / "reports" / "qa-report.yaml"
                    if qa_rep_p.is_file():
                        qa_rep_d = (
                            yaml.safe_load(qa_rep_p.read_text(encoding="utf-8")) or {}
                        )
                        slice_id_set = set(slice_cids)
                        qa_err_count = sum(
                            1
                            for f in (qa_rep_d.get("findings") or [])
                            if isinstance(f, dict)
                            and str(f.get("severity") or "").lower() == "error"
                            and int(f.get("chapter_id", -1)) in slice_id_set
                        )
                    tot_tok_e, tot_unk_e, tot_sec_e = _read_orchestrator_run_telemetry(
                        branch_e, run_id_e, wall_fallback=wall_e
                    )
                else:
                    run_id_e1 = str(uuid4())
                    t0_e1 = time.monotonic()
                    out_e1 = BookOrchestrator().start(
                        OrchestratorConfig(
                            run_id=run_id_e1,
                            workspace_root=branch_e,
                            engine="hybrid",
                            requested_engine="hybrid",
                            effective_engine="hybrid",
                            hybrid_quality_profile="easy",
                            hybrid_quality_revision=easy_revision,
                            hybrid_glossary_mode="local",
                            seed_chapters=0,
                            start_at="translate",
                            stop_after="translate",
                            global_model=models["global"],
                            translation_model=models["translation"],
                            escalation_model=models["escalation"],
                            llama_url=llama_cfg["base_url"],
                            llama_model=llama_cfg["llama_model"],
                            llama_autostart=False,
                        )
                    )
                    wall_e1 = time.monotonic() - t0_e1
                    if out_e1.status != "completed":
                        raise RuntimeError(
                            f"BookOrchestrator easy translate failed on {spec['key']}: {out_e1.status} ({out_e1.error_message})"
                        )
                    tok_e1, unk_e1, sec_e1 = _read_orchestrator_run_telemetry(
                        branch_e, run_id_e1, wall_fallback=wall_e1
                    )
                    l_texts = _load_branch_translations(branch_e, slice_cids)
                    for cid in slice_cids:
                        rel_d = f"D/ch-{cid:04d}.txt"
                        _save_private(private_dir, rel_d, l_texts[cid])
                        chapter_ckpt.setdefault(str(cid), {})["D"] = {
                            "path": rel_d,
                            "hash": _sha256_text(l_texts[cid]),
                            "sec": 0.0,
                            "preroute_tok": 0,
                            "preroute_unk": 0,
                        }
                    _flush_ckpt()

                    # Prune predecessor entry (raw not copied per §8) so BookOrchestrator qa checks slice chapters only
                    _prune_predecessor_for_slice_qa(branch_e, int(spec["predecessor"]))

                    # Mark pure author_note chapters as already audited so batched prose QA skips them
                    prov_p = branch_e / "reports" / "easy-provenance.json"
                    if prov_p.is_file():
                        prov_d = json.loads(prov_p.read_text(encoding="utf-8"))
                        cat_e = (
                            yaml.safe_load(
                                (branch_e / "chapters.yaml").read_text(encoding="utf-8")
                            )
                            or {}
                        )
                        by_id_e = {
                            int(r["chapter_id"]): r
                            for r in (cat_e.get("chapters") or [])
                        }
                        for cid in slice_cids:
                            if labels.get(cid) == "author_note" and str(cid) in prov_d:
                                tf_n = (
                                    branch_e
                                    / "translations"
                                    / str(by_id_e[cid]["translation_filename"])
                                )
                                if tf_n.is_file():
                                    prov_d[str(cid)]["qa_audited_sha256"] = sha256_file(
                                        tf_n
                                    )
                        atomic_write_text(
                            prov_p, json.dumps(prov_d, indent=2, sort_keys=True)
                        )

                    run_id_e2 = str(uuid4())
                    t0_e2 = time.monotonic()
                    out_e2 = BookOrchestrator().start(
                        OrchestratorConfig(
                            run_id=run_id_e2,
                            workspace_root=branch_e,
                            engine="hybrid",
                            requested_engine="hybrid",
                            effective_engine="hybrid",
                            hybrid_quality_profile="easy",
                            hybrid_quality_revision=easy_revision,
                            qa_repair="auto",
                            auto_approve=True,
                            seed_chapters=0,
                            start_at="qa",
                            stop_after="qa",
                            global_model=models["global"],
                            translation_model=models["translation"],
                            escalation_model=models["escalation"],
                            llama_autostart=False,
                        )
                    )
                    wall_e2 = time.monotonic() - t0_e2
                    qa_err_count = 0
                    qa_rep_p = branch_e / "reports" / "qa-report.yaml"
                    if qa_rep_p.is_file():
                        qa_rep_d = (
                            yaml.safe_load(qa_rep_p.read_text(encoding="utf-8")) or {}
                        )
                        slice_id_set = set(slice_cids)
                        qa_err_count = sum(
                            1
                            for f in (qa_rep_d.get("findings") or [])
                            if isinstance(f, dict)
                            and str(f.get("severity") or "").lower() == "error"
                            and int(f.get("chapter_id", -1)) in slice_id_set
                        )
                    if out_e2.status not in ("completed", "paused") and not (
                        out_e2.status == "blocked"
                        and out_e2.error_code == "needs_repair"
                    ):
                        raise RuntimeError(
                            f"BookOrchestrator easy qa failed on {spec['key']}: {out_e2.status} ({out_e2.error_message})"
                        )
                    tok_e2, unk_e2, sec_e2 = _read_orchestrator_run_telemetry(
                        branch_e, run_id_e2, wall_fallback=wall_e2
                    )
                    h_texts = _load_branch_translations(branch_e, slice_cids)
                    tot_sec_e = sec_e1 + sec_e2
                    tot_tok_e = tok_e1 + tok_e2
                    tot_unk_e = unk_e1 + unk_e2
                for idx_c, (cid, raw) in enumerate(chapters):
                    final_h = h_texts[cid]
                    draft_d = l_texts[cid]
                    brk_ok = _check_brackets_ok(raw, final_h)
                    for qa_mode in ("selective", "full"):
                        rel_h = f"{qa_mode}/ch-{cid:04d}-H.txt"
                        _save_private(private_dir, rel_h, final_h)
                        _record_branch_totals(
                            cid,
                            qa_mode,
                            cjk=count_cjk_chars(raw),
                            sec=tot_sec_e if idx_c == 0 else 0.0,
                            tok=tot_tok_e if idx_c == 0 else 0,
                            unk=tot_unk_e if idx_c == 0 else 0,
                            rel_path=rel_h,
                            text_hash=_sha256_text(final_h),
                            extra={
                                "brackets_ok": brk_ok,
                                "detected": [],
                                "qa_errors": qa_err_count if idx_c == 0 else 0,
                            },
                        )
                        branch_records[qa_mode][cid] = {
                            "D": draft_d,
                            "L": draft_d,
                            "H0": draft_d,
                            "H": final_h,
                            "final": final_h,
                            "brackets_ok": brk_ok,
                            "qa_errors": qa_err_count if idx_c == 0 else 0,
                        }
                _flush_ckpt()
            else:
                # Injected/mocked unified easy-v1 path (0 Gemma audit_bilingual calls + batched agy final QA)
                easy_tail = init_tail
                slice_drafts: dict[int, str] = {}
                slice_d_sec: dict[int, float] = {}
                slice_preroute: dict[int, tuple[int, int]] = {}

                # Single pre-window local glossary mining pass for the slice (preserves KV-cache)
                window_overlay = prepare_terms(
                    slice_cids[0],
                    "\n".join(r for _, r in chapters),
                    [],
                    locked_terms,
                    local=local,
                    review=None,
                )
                merged_gloss = {**locked_terms, **window_overlay.get("proposed", {})}

                prev_is_note = False
                for cid, raw in chapters:
                    is_note = labels[cid] == "author_note" or is_runtime_author_note(
                        raw
                    )
                    c_entry = chapter_ckpt.setdefault(str(cid), {})
                    cached_d = _load_verified_private(private_dir, c_entry.get("D"))
                    if cached_d is not None:
                        draft_d = cached_d
                        d_elapsed = float((c_entry.get("D") or {}).get("sec", 0.0))
                        preroute_tok = int(
                            (c_entry.get("D") or {}).get("preroute_tok", 0)
                        )
                        preroute_unk = int(
                            (c_entry.get("D") or {}).get("preroute_unk", 0)
                        )
                    else:
                        t_d = time.monotonic()
                        plan_ctx = {
                            "style": style,
                            "tail": "" if (is_note or prev_is_note) else easy_tail,
                            "glossary": merged_gloss,
                            "note": is_note,
                            "prev_is_note": prev_is_note,
                            "observed_slot": 16384,
                            "overrides": {},
                        }
                        plans = plan_easy(raw, cid, plan_ctx, 16384)
                        draft_parts: list[str] = []
                        preroute_tok = 0
                        preroute_unk = 0
                        for p_idx, p_item in enumerate(plans):
                            active_plan = p_item
                            if p_idx > 0 and draft_parts and p_item["route"] == "local":
                                s_start, s_end = p_item["span"]
                                active_plan = render_easy_span(
                                    raw_span=raw[s_start:s_end],
                                    chapter=cid,
                                    context=plan_ctx,
                                    continuation=True,
                                    continuation_tail=draft_parts[-1],
                                    slot=16384,
                                )
                            if active_plan["route"] == "local":
                                r_loc = local._chat_complete(  # noqa: SLF001
                                    active_plan["messages"],
                                    max_tokens=min(
                                        8192, max(512, active_plan["max_tokens"])
                                    ),
                                    temperature=EASY_SAMPLING["temperature"],
                                    top_p=EASY_SAMPLING["top_p"],
                                    top_k=EASY_SAMPLING["top_k"],
                                    min_p=EASY_SAMPLING["min_p"],
                                    cache_prompt=True,
                                    logit_bias=local._ensure_cjk_logit_bias(),  # noqa: SLF001
                                )
                                piece = (
                                    _clean_continuation_piece(r_loc.content)
                                    if p_idx > 0
                                    else r_loc.content
                                )
                                draft_parts.append(piece)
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
                    slice_drafts[cid] = draft_d
                    slice_d_sec[cid] = d_elapsed
                    slice_preroute[cid] = (preroute_tok, preroute_unk)
                    if not is_note:
                        easy_tail = draft_d
                    prev_is_note = is_note

                # Batched agy final QA across slice (DEFAULT_QA_BATCH_MAX_CHAPTERS / DEFAULT_QA_BATCH_MAX_CJK)
                if not all_easy_cached:
                    final_h_map: dict[int, str] = dict(slice_drafts)
                    batch_items = [
                        {
                            "chapter_id": cid,
                            "raw": dedup_leading_chapter_headers(raw),
                            "vi": slice_drafts[cid],
                            "cjk": count_cjk_chars(dedup_leading_chapter_headers(raw)),
                            "is_note": labels[cid] == "author_note"
                            or is_runtime_author_note(raw),
                        }
                        for cid, raw in chapters
                    ]
                    qa_batches = batch_easy_chapters_for_qa(
                        batch_items,
                        max_chapters=DEFAULT_QA_BATCH_MAX_CHAPTERS,
                        max_cjk=DEFAULT_QA_BATCH_MAX_CJK,
                    )
                    qa_tok_total = 0
                    qa_unk_total = 0
                    qa_sec_total = 0.0
                    style_tone = str(style.get("tone") or "")
                    codes_str = ", ".join(SEVERE_DEFECT_CODES)

                    for b_idx, batch in enumerate(qa_batches, start=1):
                        ch_blocks = []
                        for item in batch:
                            interleaved = format_interleaved_bilingual_chapter(
                                item["raw"], item["vi"]
                            )
                            ch_blocks.append(
                                f"=== CHAPTER {item['chapter_id']} ===\n"
                                f"<aligned_bilingual>\n{interleaved}\n</aligned_bilingual>"
                            )
                        b_prompt = (
                            "Bạn là biên tập viên song ngữ Trung–Việt ĐỘC LẬP. "
                            f"CHỈ báo các lỗi NGHIÊM TRỌNG thuộc 7 mã [{codes_str}] và trả `patches` 1-indexed. "
                            'Chỉ trả JSON: {"chapters": {"<cid>": {"defects": [...], "patches": [{"line": <int>, "text": "..."}]}}}.\n\n'
                            + "\n\n".join(ch_blocks)
                        )
                        txt_b, u_b, el_b = _agy_call(
                            b_prompt,
                            model=models["escalation"],
                            phase=f"final_qa_batch_{spec['key']}_{b_idx}",
                        )
                        qa_sec_total += el_b
                        tok_b = inclusive_tokens(u_b)
                        if tok_b is None:
                            qa_unk_total += 1
                        else:
                            qa_tok_total += tok_b
                        parsed_b = _parse_json_from_text(txt_b) or {}
                        ch_res_b = (
                            parsed_b.get("chapters")
                            if isinstance(parsed_b.get("chapters"), dict)
                            else {}
                        )
                        for item in batch:
                            cid_b = int(item["chapter_id"])
                            ch_out = ch_res_b.get(str(cid_b)) or ch_res_b.get(cid_b)
                            if isinstance(ch_out, dict) and isinstance(
                                ch_out.get("patches"), list
                            ):
                                patched = validate_bilingual_patch(
                                    item["raw"],
                                    item["vi"],
                                    ch_out["patches"],
                                    tone=style_tone,
                                )
                                if patched is not None:
                                    final_h_map[cid_b] = patched

                    for idx_c, (cid, raw) in enumerate(chapters):
                        cjk = count_cjk_chars(raw)
                        draft_d = slice_drafts[cid]
                        final_h = final_h_map[cid]
                        brk_ok = _check_brackets_ok(raw, final_h)
                        pr_tok, pr_unk = slice_preroute[cid]
                        ch_tok = pr_tok + (qa_tok_total if idx_c == 0 else 0)
                        ch_unk = pr_unk + (qa_unk_total if idx_c == 0 else 0)
                        ch_sec = slice_d_sec[cid] + (
                            qa_sec_total if idx_c == 0 else 0.0
                        )
                        for qa_mode in ("selective", "full"):
                            rel_h = f"{qa_mode}/ch-{cid:04d}-H.txt"
                            _save_private(private_dir, rel_h, final_h)
                            _record_branch_totals(
                                cid,
                                qa_mode,
                                cjk=cjk,
                                sec=ch_sec,
                                tok=ch_tok,
                                unk=ch_unk,
                                rel_path=rel_h,
                                text_hash=_sha256_text(final_h),
                                extra={"brackets_ok": brk_ok, "detected": []},
                            )
                            branch_records[qa_mode][cid] = {
                                "D": draft_d,
                                "L": draft_d,
                                "H0": draft_d,
                                "H": final_h,
                                "final": final_h,
                                "brackets_ok": brk_ok,
                            }
                    _flush_ckpt()
                else:
                    for cid, raw in chapters:
                        c_entry = chapter_ckpt.get(str(cid), {})
                        draft_d = slice_drafts[cid]
                        for qa_mode in ("selective", "full"):
                            cached_h = _load_verified_private(
                                private_dir, c_entry.get(qa_mode)
                            )
                            assert cached_h is not None
                            branch_records[qa_mode][cid] = {
                                "D": draft_d,
                                "L": draft_d,
                                "H0": draft_d,
                                "H": cached_h,
                                "final": cached_h,
                                "brackets_ok": bool(
                                    (c_entry.get(qa_mode) or {}).get(
                                        "brackets_ok", _check_brackets_ok(raw, cached_h)
                                    )
                                ),
                            }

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
                if suite_name in ("v2130", "v2131"):
                    products = {
                        "L0": branch_records["L0"][cid]["final"],
                        "A": branch_records["A"][cid]["final"],
                        "selective_L": branch_records["selective"][cid]["L"],
                        "selective_H": branch_records["selective"][cid]["H"],
                    }
                else:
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
                    glossary_text=_format_glossary_text(locked_terms, raw),
                )
                if suite_name in ("v2130", "v2131"):
                    graded["full_L"] = dict(graded["selective_L"])
                    graded["full_H"] = dict(graded["selective_H"])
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
            agy_errors = 0
            failed_notes = 0
            brackets_failed = 0
            incomplete = False
            for cid, r in sorted(recs.items()):
                if labels[cid] == "author_note":
                    gh = r.get("grade_H") or {}
                    if gh.get("status") != "note_checked" or not gh.get("note_passed"):
                        failed_notes += 1
                    continue
                ga_obj = branch_records["A"][cid].get("grade") or {}
                ga = ga_obj.get("score")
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
                agy_errors += int(ga_obj.get("errors", 0))
                if gh_obj.get("brackets_ok") is False or r.get("brackets_ok") is False:
                    brackets_failed += 1
            cost_ratio = ratio_of_sums(
                [float(totals_tok[mode_name])], [float(max(1, totals_tok["A"]))]
            )
            l0_speed = totals_cjk["L0"] / max(0.001, totals_sec["L0"])
            m_speed = totals_cjk[mode_name] / max(0.001, totals_sec[mode_name])
            is_complete = (not incomplete) and len(recs) == 15
            return {
                "qa_mode": mode_name,
                "local": fmean(l_scores) if l_scores else None,
                "hybrid": fmean(h_scores) if h_scores else None,
                "agy": fmean(a_scores) if a_scores else None,
                "cost_ratio": cost_ratio,
                "throughput_ratio": m_speed / max(0.001, l0_speed),
                "errors": errors,
                "agy_errors": agy_errors,
                "failed_notes": failed_notes,
                "qa_errors": sum(int(r.get("qa_errors", 0)) for r in recs.values()),
                "brackets_failed": brackets_failed,
                "complete": is_complete,
                "local_status": "ok" if is_complete else "not_measured",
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


def _load_locks_file(root: Path) -> dict[str, Any]:
    locks: dict[str, Any] = {}
    lp = Path(root) / "locks.json"
    fp = Path(root) / "freeze.json"
    if lp.is_file():
        locks.update(json.loads(lp.read_text(encoding="utf-8")))
    if fp.is_file():
        fz = json.loads(fp.read_text(encoding="utf-8"))
        if fz.get("freeze_digest"):
            locks.setdefault("freeze_digest", fz["freeze_digest"])
    return locks


def _decide_book_route(
    books: Path,
    book: str,
    specs_for_book: list[dict[str, Any]],
    *,
    anchors: dict[str, Any] | None,
    locks: dict[str, Any],
    agy_call: Callable[..., tuple[str, dict[str, int] | None, float]],
    local: Any,
    models: dict[str, str],
    suite_name: str = "v2120",
    out_root: Path | None = None,
    use_orchestrator: bool = False,
    llama_cfg: dict[str, Any] | None = None,
    env_file: Path | None = None,
) -> dict[str, Any]:
    """Compute pre-score difficulty classification and optional probe decision."""
    bdir = Path(books) / book
    cat_raw = yaml.safe_load((bdir / "chapters.yaml").read_text(encoding="utf-8")) or {}
    st_raw = yaml.safe_load((bdir / "state.yaml").read_text(encoding="utf-8")) or {}
    cat_by_id = {int(e["chapter_id"]): e for e in (cat_raw.get("chapters") or [])}
    st_by_id = {int(e["chapter_id"]): e for e in (st_raw.get("chapters") or [])}
    excluded = excluded_chapters_for_book(book)
    avail = [
        cid
        for cid in sorted(cat_by_id)
        if cid not in excluded
        and (bdir / "raw" / str(cat_by_id[cid]["raw_filename"])).is_file()
        and authorize_read(book, cid, "raw", "eval", locks)
    ]
    if not avail:
        avail = [
            cid
            for cid in sorted(cat_by_id)
            if (bdir / "raw" / str(cat_by_id[cid]["raw_filename"])).is_file()
            and authorize_read(book, cid, "raw", "eval", locks)
        ]
    if len(avail) > 160:
        step = max(1, (len(avail) - 30) // 3)
        selected_set: set[int] = set()
        for q in range(4):
            q_start = min(len(avail) - 30, q * step)
            selected_set.update(avail[q_start : q_start + 30])
        allowed = sorted(selected_set)
    else:
        allowed = avail

    def _reader(cid: int) -> tuple[str, str]:
        fname = str(cat_by_id[cid]["raw_filename"])
        p_raw = bdir / "raw" / fname
        text = p_raw.read_text(encoding="utf-8")
        expected = ((st_by_id.get(cid) or {}).get("raw") or {}).get("sha256") or ""
        actual = _sha256_text(text)
        if expected and actual != expected:
            if sha256(p_raw.read_bytes()).hexdigest() != expected:
                raise ValueError(f"hash mismatch for {book} ch.{cid}")
            return text, actual
        return text, expected or actual

    rows, _dups = read_allowed_chapters(allowed, set(), _reader)
    windows = extract_windows(rows)
    if anchors and windows:
        cls_out = classify(windows, anchors)
    else:
        cls_out = {"label": "uncertain", "score": None, "prose_count": len(rows)}

    label = str(cls_out.get("label") or "uncertain")
    probe_tok = 0
    probe_sec = 0.0
    ood_info = cls_out.get("ood")
    source_review: dict[str, Any] | None = None
    probe_verdict: dict[str, Any] | None = None
    if label == "easy":
        choice = "hybrid"
    elif label == "hard":
        choice = "agy"
    elif suite_name in ("v2130", "v2131"):
        from dich_truyen_agent.orchestrator.book_router import (
            evaluate_probe_results,
            select_source_samples,
        )
        from tools.hybrid_benchmark.v2120.workspace import _filter_snapshot_glossary

        eval_cids: set[int] = set()
        for sp in specs_for_book:
            eval_cids.update(range(int(sp["start"]), int(sp["end"]) + 1))
        source_rows = [(cid, txt) for cid, txt in rows if cid not in eval_cids]
        samples = select_source_samples(source_rows)
        sample_ids = [s["sample_id"] for s in samples]
        src_prompt = (
            "Evaluate the literary difficulty of these Chinese novel excerpts for a "
            "local 26B QAT translation model. Return ONLY strict JSON: "
            '{"role":"source","label":"easy"|"hard"|"uncertain",'
            '"confidence":"high"|"medium"|"low","insufficient_data":false,"sample_ids":[...]}.\n\n'
            + json.dumps(
                {"sample_ids": sample_ids, "samples": samples}, ensure_ascii=False
            )
        )
        sr_txt, sr_u, sr_el = agy_call(
            src_prompt, model=models["escalation"], phase=f"source_review_{book}"
        )
        probe_sec += float(sr_el)
        sr_tok = inclusive_tokens(sr_u)
        if sr_tok is not None:
            probe_tok += sr_tok
        parsed_sr = _parse_json_from_text(sr_txt)
        if not isinstance(parsed_sr, dict) or parsed_sr.get("label") not in (
            "easy",
            "hard",
            "uncertain",
        ):
            return {
                "book": book,
                "classification_label": label,
                "score": cls_out.get("score"),
                "router_choice": "agy",
                "probe_tokens": probe_tok,
                "probe_seconds": round(probe_sec, 2),
                "ood": ood_info,
                "source_review": {
                    "status": "error",
                    "reason": "malformed_source_review_json",
                },
                "probe_verdict": None,
            }
        source_review = parsed_sr
        if source_review.get("insufficient_data") or (
            source_review.get("label") == "hard"
            and source_review.get("confidence") == "high"
        ):
            return {
                "book": book,
                "classification_label": label,
                "score": cls_out.get("score"),
                "router_choice": "agy",
                "probe_tokens": probe_tok,
                "probe_seconds": round(probe_sec, 2),
                "ood": ood_info,
                "source_review": source_review,
                "probe_verdict": None,
            }

        probe_cids = list(range(4, 9))
        probe_pred = 3
        can_probe = (
            probe_pred in cat_by_id
            and authorize_read(book, probe_pred, "translation", "eval", locks)
            and (
                bdir
                / "translations"
                / str(cat_by_id[probe_pred]["translation_filename"])
            ).is_file()
            and all(
                cid in cat_by_id
                and authorize_read(book, cid, "raw", "eval", locks)
                and (bdir / "raw" / str(cat_by_id[cid]["raw_filename"])).is_file()
                for cid in probe_cids
            )
        )
        if not can_probe:
            probe_verdict = {
                "status": "decided",
                "passed": False,
                "reason": "probe_chapters_unavailable",
            }
            choice = "agy"
        else:
            probe_clone_root = (
                (out_root or Path(tempfile.gettempdir()))
                / "eval"
                / "probe_clones"
                / book
            )
            if probe_clone_root.exists():
                shutil.rmtree(probe_clone_root, ignore_errors=True)
            probe_raw_ws = probe_clone_root / "raw_slice"
            (probe_raw_ws / "raw").mkdir(parents=True, exist_ok=True)
            (probe_raw_ws / "translations").mkdir(parents=True, exist_ok=True)
            (probe_raw_ws / "reports").mkdir(parents=True, exist_ok=True)
            for meta_name in ("book.yaml", "style.yaml"):
                mp = bdir / meta_name
                if mp.is_file():
                    shutil.copy2(mp, probe_raw_ws / meta_name)
            snap_p = (
                bdir
                / "checkpoints"
                / "glossary-snapshots"
                / f"chapter-{probe_pred:04d}.yaml"
            )
            gloss_data: dict[str, Any] = {"schema_version": 1, "terms": {}}
            if snap_p.is_file():
                raw_gd = yaml.safe_load(snap_p.read_text(encoding="utf-8")) or {}
                gloss_data = _filter_snapshot_glossary(raw_gd, probe_pred)
            (probe_raw_ws / "glossary.yaml").write_text(
                yaml.safe_dump(gloss_data, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            pred_name = str(cat_by_id[probe_pred]["translation_filename"])
            shutil.copy2(
                bdir / "translations" / pred_name,
                probe_raw_ws / "translations" / pred_name,
            )
            slice_cat = [cat_by_id[probe_pred]]
            slice_st = [st_by_id[probe_pred]]
            for cid in probe_cids:
                rname = str(cat_by_id[cid]["raw_filename"])
                shutil.copy2(bdir / "raw" / rname, probe_raw_ws / "raw" / rname)
                slice_cat.append(cat_by_id[cid])
                slice_st.append(
                    {
                        **st_by_id[cid],
                        "translation": {"status": "pending"},
                    }
                )
            (probe_raw_ws / "chapters.yaml").write_text(
                yaml.safe_dump(
                    {"schema_version": 1, "chapters": slice_cat},
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            (probe_raw_ws / "state.yaml").write_text(
                yaml.safe_dump(
                    {"schema_version": 1, "chapters": slice_st},
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )

            probe_drafts: dict[int, str] = {}
            if use_orchestrator:
                probe_branch = _prepare_orchestrator_branch_clone(
                    probe_raw_ws, probe_clone_root / "branch-easy"
                )
                resolved_llama_cfg = (
                    llama_cfg
                    if llama_cfg is not None
                    else (
                        _load_llama_settings(env_file) if env_file is not None else {}
                    )
                )
                llama_url = getattr(local, "base_url", None) or resolved_llama_cfg.get(
                    "base_url"
                )
                llama_model = getattr(
                    local, "llama_model", None
                ) or resolved_llama_cfg.get("llama_model")
                out_p = BookOrchestrator().start(
                    OrchestratorConfig(
                        run_id=str(uuid4()),
                        workspace_root=probe_branch,
                        engine="hybrid",
                        requested_engine="hybrid",
                        effective_engine="hybrid",
                        hybrid_quality_profile="easy",
                        hybrid_quality_revision="easy-v2",
                        hybrid_glossary_mode="local",
                        seed_chapters=0,
                        start_at="translate",
                        stop_after="translate",
                        global_model=models["global"],
                        translation_model=models["translation"],
                        escalation_model=models["escalation"],
                        llama_url=str(llama_url)
                        if llama_url
                        else "http://127.0.0.1:1235",
                        llama_model=str(llama_model) if llama_model else None,
                        llama_autostart=False,
                    )
                )
                if out_p.status != "completed":
                    probe_verdict = {
                        "status": "decided",
                        "passed": False,
                        "reason": f"probe_orchestrator_{out_p.status}",
                    }
                    choice = "agy"
                else:
                    probe_drafts = _load_branch_translations(probe_branch, probe_cids)
            else:
                style_p = (
                    yaml.safe_load(
                        (probe_raw_ws / "style.yaml").read_text(encoding="utf-8")
                    )
                    if (probe_raw_ws / "style.yaml").is_file()
                    else {"name": "general"}
                ) or {"name": "general"}
                gloss_terms = dict(gloss_data.get("terms") or {})
                p_tail = (probe_raw_ws / "translations" / pred_name).read_text(
                    encoding="utf-8"
                )
                for cid in probe_cids:
                    raw_p = dedup_leading_chapter_headers(
                        (
                            probe_raw_ws / "raw" / str(cat_by_id[cid]["raw_filename"])
                        ).read_text(encoding="utf-8")
                    )
                    probe_plans = plan_easy(
                        raw_p,
                        cid,
                        {
                            "style": style_p,
                            "tail": p_tail,
                            "glossary": gloss_terms,
                            "note": False,
                            "observed_slot": 16384,
                            "overrides": {},
                        },
                        16384,
                    )
                    cand_parts: list[str] = []
                    for p_item in probe_plans:
                        if p_item["route"] == "local" and hasattr(
                            local, "_chat_complete"
                        ):
                            r_probe = local._chat_complete(  # noqa: SLF001
                                p_item["messages"],
                                max_tokens=min(
                                    8192, max(512, int(p_item["max_tokens"]))
                                ),
                                temperature=EASY_SAMPLING["temperature"],
                                top_p=EASY_SAMPLING["top_p"],
                                top_k=EASY_SAMPLING["top_k"],
                                min_p=EASY_SAMPLING["min_p"],
                                cache_prompt=True,
                                logit_bias=local._ensure_cjk_logit_bias(),  # noqa: SLF001
                            )
                            cand_parts.append(
                                normalize_cjk_punctuation(r_probe.content)
                            )
                    cand_vi = "\n\n".join(cand_parts).strip()
                    probe_drafts[cid] = cand_vi
                    p_tail = cand_vi

            if probe_verdict is None:
                probe_rows: list[dict[str, Any]] = []
                for cid in probe_cids:
                    raw_p = dedup_leading_chapter_headers(
                        (
                            probe_raw_ws / "raw" / str(cat_by_id[cid]["raw_filename"])
                        ).read_text(encoding="utf-8")
                    )
                    cand_vi = probe_drafts[cid]
                    probe_prompt = (
                        f"Score this local Vietnamese draft for chapter {cid} against the Chinese source (0..10). "
                        "Return ONLY strict JSON: "
                        f'{{"role":"probe","chapter_id":{cid},"local_score":float,"hybrid_score":float,'
                        '"final_errors":int,"note_passed":true|false}.\n\n'
                        f"<source>\n{raw_p[:6000]}\n</source>\n\n"
                        f"<candidate>\n{cand_vi[:12000]}\n</candidate>"
                    )
                    txt, u_p, el_p = agy_call(
                        probe_prompt,
                        model=models["escalation"],
                        phase=f"probe_{book}_ch{cid}",
                    )
                    probe_sec += float(el_p)
                    tok = inclusive_tokens(u_p)
                    if tok is not None:
                        probe_tok += tok
                    parsed = _parse_json_from_text(txt) or {}
                    is_note = is_runtime_author_note(raw_p)
                    probe_rows.append(
                        {
                            "chapter_id": cid,
                            "local_score": parsed.get("local_score"),
                            "hybrid_score": parsed.get("hybrid_score"),
                            "final_errors": int(parsed.get("final_errors") or 0),
                            "note_passed": bool(parsed.get("note_passed", True)),
                            "is_note": is_note,
                        }
                    )
                probe_verdict = evaluate_probe_results(probe_rows)
                choice = "hybrid" if probe_verdict.get("passed") else "agy"
    else:
        # Run a 1-chapter disposable local draft + isolated agy monitor probe
        first_cid = int(specs_for_book[0]["start"])
        fname = str(cat_by_id[first_cid]["raw_filename"])
        raw_p = dedup_leading_chapter_headers(
            (bdir / "raw" / fname).read_text(encoding="utf-8")
        )
        style_p = (
            yaml.safe_load((bdir / "style.yaml").read_text(encoding="utf-8"))
            if (bdir / "style.yaml").is_file()
            else {"name": "general"}
        ) or {"name": "general"}
        probe_plans = plan_easy(
            raw_p,
            first_cid,
            {
                "style": style_p,
                "tail": "",
                "glossary": {},
                "note": False,
                "observed_slot": 16384,
                "overrides": {},
            },
            16384,
        )
        cand_parts: list[str] = []
        for p_item in probe_plans:
            if p_item["route"] == "local" and hasattr(local, "_chat_complete"):
                r_probe = local._chat_complete(  # noqa: SLF001
                    p_item["messages"],
                    max_tokens=min(8192, max(512, int(p_item["max_tokens"]))),
                    temperature=EASY_SAMPLING["temperature"],
                    top_p=EASY_SAMPLING["top_p"],
                    top_k=EASY_SAMPLING["top_k"],
                    min_p=EASY_SAMPLING["min_p"],
                    cache_prompt=False,
                    logit_bias=local._ensure_cjk_logit_bias(),  # noqa: SLF001
                )
                cand_parts.append(normalize_cjk_punctuation(r_probe.content))
        cand_vi = "\n\n".join(cand_parts).strip()
        probe_prompt = (
            f"Chấm bản dịch thử chương {first_cid} (thang 0..10, kiểm tra lỗi nghiêm trọng và ngoặc 【…】->[…]). "
            'Chỉ trả JSON: {"score": float, "errors": int, "brackets_ok": true|false}.\n\n'
            f"<source>\n{raw_p[:6000]}\n</source>\n\n"
            f"<candidate>\n{cand_vi[:12000]}\n</candidate>"
        )
        txt, u_p, el_p = agy_call(
            probe_prompt, model=models["escalation"], phase=f"probe_{book}"
        )
        probe_sec = float(el_p)
        tok = inclusive_tokens(u_p)
        if tok is not None:
            probe_tok = tok
        parsed = _parse_json_from_text(txt) or {}
        p_score = float(parsed.get("score") or 0.0)
        p_err = int(parsed.get("errors") or 0)
        p_brk = bool(parsed.get("brackets_ok", False))
        choice = "hybrid" if (p_score >= 8.0 and p_err == 0 and p_brk) else "agy"

    out_decision: dict[str, Any] = {
        "book": book,
        "classification_label": label,
        "score": cls_out.get("score"),
        "router_choice": choice,
        "probe_tokens": probe_tok,
        "probe_seconds": round(probe_sec, 2),
    }
    if suite_name in ("v2130", "v2131"):
        out_decision["ood"] = ood_info
        out_decision["source_review"] = source_review
        out_decision["probe_verdict"] = probe_verdict
    return out_decision


def _run_slices_stage(
    *,
    stage_dir: Path,
    specs: list[dict[str, Any]],
    books: Path,
    locks: dict[str, Any],
    models: dict[str, str],
    llama_cfg: dict[str, Any],
    mgr: Any,
    local: Any,
    agy_call: Callable[..., tuple[str, dict[str, int] | None, float]],
    use_orchestrator: bool,
    seed_prefix: str,
    presealed_labels: dict[str, dict[int, str]] | None = None,
    suite_name: str = "v2120",
) -> tuple[dict[str, dict[str, Any]], bool, bool]:
    """Execute A, L0, easy-v1/easy-v2, and isolated blind grading across a list of slice specs."""
    easy_revision = "easy-v2" if suite_name in ("v2130", "v2131") else "easy-v1"
    private_dir = stage_dir / "private"
    clones_dir = stage_dir / "clones"
    for d in (stage_dir, private_dir, clones_dir):
        d.mkdir(parents=True, exist_ok=True)

    ckpt_path = stage_dir / "stage_checkpoint.json"
    per_slice: dict[str, dict[str, Any]] = {}
    if ckpt_path.is_file():
        per_slice = json.loads(ckpt_path.read_text(encoding="utf-8"))

    started_by_run = False
    server_stopped = False
    try:
        pending = [s for s in specs if not per_slice.get(s["key"], {}).get("complete")]
        if pending and not mgr.is_healthy():
            mgr.start()
            started_by_run = bool(getattr(mgr, "owned_process", True))

        for spec in specs:
            skey = spec["key"]
            if per_slice.get(skey, {}).get("complete"):
                continue
            clone_base = clones_dir / skey
            if clone_base.exists():
                existing = sorted(clone_base.glob(f"{skey}-*/{skey}"))
                clone = (
                    existing[0]
                    if existing
                    else prepare_slice(
                        Path(books) / spec["book"], clone_base, spec, locks
                    )
                )
            else:
                clone = prepare_slice(
                    Path(books) / spec["book"], clone_base, spec, locks
                )

            chapters, init_tail, style, locked_terms = _load_slice_chapters(clone, spec)
            slice_cids = [cid for cid, _ in chapters]
            s_state = per_slice.setdefault(
                skey,
                {
                    "book": spec["book"],
                    "group": spec["group"],
                    "complete": False,
                    "cjk": sum(count_cjk_chars(raw) for _, raw in chapters),
                    "chapters": {},
                },
            )
            s_labels: dict[int, str] = {
                int(k): v for k, v in (s_state.get("labels") or {}).items()
            }
            s_labels.update(dict((presealed_labels or {}).get(skey) or {}))
            for cid, raw in chapters:
                if cid not in s_labels:
                    lbl, _u, _e = _label_source_chapter(
                        cid, raw, agy_call=agy_call, model=models["escalation"]
                    )
                    s_labels[cid] = lbl
            s_state["labels"] = {str(k): v for k, v in sorted(s_labels.items())}
            _save_private(
                private_dir, f"{skey}-labels.json", json.dumps(s_labels, indent=2)
            )
            atomic_write_text(
                ckpt_path, json.dumps(per_slice, indent=2, sort_keys=True)
            )

            def _try_reload_branch(b_dir: str) -> dict[int, str] | None:
                loaded: dict[int, str] = {}
                for cid in slice_cids:
                    p = private_dir / f"{skey}/{b_dir}/ch-{cid:04d}.txt"
                    if not p.is_file():
                        return None
                    loaded[cid] = p.read_text(encoding="utf-8")
                return loaded

            a_texts: dict[int, str] = (
                _try_reload_branch("A") if s_state.get("a_done") else None
            ) or {}
            l0_texts: dict[int, str] = (
                _try_reload_branch("L0") if s_state.get("l0_done") else None
            ) or {}
            l_texts: dict[int, str] = (
                _try_reload_branch("L") if s_state.get("easy_done") else None
            ) or {}
            h_texts: dict[int, str] = (
                _try_reload_branch("H") if s_state.get("easy_done") else None
            ) or {}

            if use_orchestrator:
                # 1. Pure agy (A)
                if not a_texts:
                    br_a = _prepare_orchestrator_branch_clone(
                        clone, clones_dir / skey / "branch-A"
                    )
                    rid_a = str(uuid4())
                    t0 = time.monotonic()
                    out_a = BookOrchestrator().start(
                        OrchestratorConfig(
                            run_id=rid_a,
                            workspace_root=br_a,
                            engine="agy",
                            requested_engine="agy",
                            effective_engine="agy",
                            seed_chapters=0,
                            start_at="translate",
                            stop_after="translate",
                            global_model=models["global"],
                            translation_model=models["translation"],
                            escalation_model=models["escalation"],
                            llama_autostart=False,
                        )
                    )
                    wall_a = time.monotonic() - t0
                    if out_a.status != "completed":
                        raise RuntimeError(f"A failed on {skey}: {out_a.status}")
                    tok_a, unk_a, sec_a = _read_orchestrator_run_telemetry(
                        br_a, rid_a, wall_fallback=wall_a
                    )
                    a_texts = _load_branch_translations(br_a, slice_cids)
                    for cid in slice_cids:
                        _save_private(
                            private_dir, f"{skey}/A/ch-{cid:04d}.txt", a_texts[cid]
                        )
                    s_state.update(a_done=True, tok_a=tok_a, unk_a=unk_a, sec_a=sec_a)
                    atomic_write_text(
                        ckpt_path, json.dumps(per_slice, indent=2, sort_keys=True)
                    )

                # 2. Legacy hybrid (L0)
                if not l0_texts:
                    br_l0 = _prepare_orchestrator_branch_clone(
                        clone, clones_dir / skey / "branch-L0"
                    )
                    rid_l0 = str(uuid4())
                    t0 = time.monotonic()
                    out_l0 = BookOrchestrator().start(
                        OrchestratorConfig(
                            run_id=rid_l0,
                            workspace_root=br_l0,
                            engine="hybrid",
                            requested_engine="hybrid",
                            effective_engine="hybrid",
                            hybrid_quality_profile="legacy",
                            hybrid_quality_revision="legacy-v2112",
                            hybrid_glossary_mode=llama_cfg["hybrid_glossary_mode"],
                            seed_chapters=0,
                            start_at="translate",
                            stop_after="translate",
                            global_model=models["global"],
                            translation_model=models["translation"],
                            escalation_model=models["escalation"],
                            llama_url=llama_cfg["base_url"],
                            llama_model=llama_cfg["llama_model"],
                            llama_autostart=False,
                        )
                    )
                    wall_l0 = time.monotonic() - t0
                    if out_l0.status != "completed":
                        raise RuntimeError(f"L0 failed on {skey}: {out_l0.status}")
                    _tl0, _ul0, sec_l0 = _read_orchestrator_run_telemetry(
                        br_l0, rid_l0, wall_fallback=wall_l0
                    )
                    l0_texts = _load_branch_translations(br_l0, slice_cids)
                    for cid in slice_cids:
                        _save_private(
                            private_dir, f"{skey}/L0/ch-{cid:04d}.txt", l0_texts[cid]
                        )
                    s_state.update(l0_done=True, sec_l0=sec_l0)
                    atomic_write_text(
                        ckpt_path, json.dumps(per_slice, indent=2, sort_keys=True)
                    )

                # 3. Easy-v1/Easy-v2 (translate -> L/H0, qa -> H)
                if not l_texts or not h_texts:
                    br_e = _prepare_orchestrator_branch_clone(
                        clone, clones_dir / skey / "branch-easy"
                    )
                    if suite_name == "v2131":
                        rid_e = str(uuid4())
                        t0 = time.monotonic()
                        out_e = BookOrchestrator().start(
                            OrchestratorConfig(
                                run_id=rid_e,
                                workspace_root=br_e,
                                engine="hybrid",
                                requested_engine="hybrid",
                                effective_engine="hybrid",
                                hybrid_quality_profile="easy",
                                hybrid_quality_revision=easy_revision,
                                hybrid_glossary_mode="local",
                                qa_repair="auto",
                                auto_approve=True,
                                seed_chapters=0,
                                start_at="translate",
                                stop_after="qa",
                                global_model=models["global"],
                                translation_model=models["translation"],
                                escalation_model=models["escalation"],
                                llama_url=llama_cfg["base_url"],
                                llama_model=llama_cfg["llama_model"],
                                llama_autostart=False,
                            )
                        )
                        wall_e = time.monotonic() - t0
                        _ok_paused = (
                            out_e.status == "paused"
                            and out_e.pending_approval == "qa_approval"
                            and not out_e.error_code
                        )
                        if (
                            out_e.status != "completed"
                            and not _ok_paused
                            and not (
                                out_e.status == "blocked"
                                and out_e.error_code == "needs_repair"
                            )
                        ):
                            raise RuntimeError(
                                f"easy translate+qa failed on {skey}: {out_e.status}"
                            )
                        l_texts, h_texts = _load_single_pass_easy_texts(
                            br_e, rid_e, slice_cids, s_labels
                        )
                        qa_err_count = 0
                        qa_rep_p = br_e / "reports" / "qa-report.yaml"
                        if qa_rep_p.is_file():
                            qa_rep_d = (
                                yaml.safe_load(qa_rep_p.read_text(encoding="utf-8"))
                                or {}
                            )
                            slice_set = set(slice_cids)
                            qa_err_count = sum(
                                1
                                for f in (qa_rep_d.get("findings") or [])
                                if isinstance(f, dict)
                                and str(f.get("severity") or "").lower() == "error"
                                and int(f.get("chapter_id", -1)) in slice_set
                            )
                        tok_e, unk_e, sec_e = _read_orchestrator_run_telemetry(
                            br_e, rid_e, wall_fallback=wall_e
                        )
                    else:
                        rid_e1 = str(uuid4())
                        t0 = time.monotonic()
                        out_e1 = BookOrchestrator().start(
                            OrchestratorConfig(
                                run_id=rid_e1,
                                workspace_root=br_e,
                                engine="hybrid",
                                requested_engine="hybrid",
                                effective_engine="hybrid",
                                hybrid_quality_profile="easy",
                                hybrid_quality_revision=easy_revision,
                                hybrid_glossary_mode="local",
                                seed_chapters=0,
                                start_at="translate",
                                stop_after="translate",
                                global_model=models["global"],
                                translation_model=models["translation"],
                                escalation_model=models["escalation"],
                                llama_url=llama_cfg["base_url"],
                                llama_model=llama_cfg["llama_model"],
                                llama_autostart=False,
                            )
                        )
                        wall_e1 = time.monotonic() - t0
                        if out_e1.status != "completed":
                            raise RuntimeError(
                                f"easy translate failed on {skey}: {out_e1.status}"
                            )
                        tok_e1, unk_e1, sec_e1 = _read_orchestrator_run_telemetry(
                            br_e, rid_e1, wall_fallback=wall_e1
                        )
                        l_texts = _load_branch_translations(br_e, slice_cids)
                        _prune_predecessor_for_slice_qa(br_e, int(spec["predecessor"]))

                        # Mark pure author_note chapters as audited so batched prose QA skips them
                        prov_p = br_e / "reports" / "easy-provenance.json"
                        if prov_p.is_file():
                            prov_d = json.loads(prov_p.read_text(encoding="utf-8"))
                            cat_e = (
                                yaml.safe_load(
                                    (br_e / "chapters.yaml").read_text(encoding="utf-8")
                                )
                                or {}
                            )
                            by_id_e = {
                                int(r["chapter_id"]): r
                                for r in (cat_e.get("chapters") or [])
                            }
                            for cid in slice_cids:
                                if (
                                    s_labels.get(cid) == "author_note"
                                    and str(cid) in prov_d
                                ):
                                    tf_n = (
                                        br_e
                                        / "translations"
                                        / str(by_id_e[cid]["translation_filename"])
                                    )
                                    if tf_n.is_file():
                                        prov_d[str(cid)]["qa_audited_sha256"] = (
                                            sha256_file(tf_n)
                                        )
                            atomic_write_text(
                                prov_p, json.dumps(prov_d, indent=2, sort_keys=True)
                            )

                        rid_e2 = str(uuid4())
                        t0 = time.monotonic()
                        out_e2 = BookOrchestrator().start(
                            OrchestratorConfig(
                                run_id=rid_e2,
                                workspace_root=br_e,
                                engine="hybrid",
                                requested_engine="hybrid",
                                effective_engine="hybrid",
                                hybrid_quality_profile="easy",
                                hybrid_quality_revision=easy_revision,
                                qa_repair="auto",
                                auto_approve=True,
                                seed_chapters=0,
                                start_at="qa",
                                stop_after="qa",
                                global_model=models["global"],
                                translation_model=models["translation"],
                                escalation_model=models["escalation"],
                                llama_autostart=False,
                            )
                        )
                        wall_e2 = time.monotonic() - t0
                        if out_e2.status not in ("completed", "paused") and not (
                            out_e2.status == "blocked"
                            and out_e2.error_code == "needs_repair"
                        ):
                            raise RuntimeError(
                                f"easy qa failed on {skey}: {out_e2.status}"
                            )
                        qa_err_count = 0
                        qa_rep_p = br_e / "reports" / "qa-report.yaml"
                        if qa_rep_p.is_file():
                            qa_rep_d = (
                                yaml.safe_load(qa_rep_p.read_text(encoding="utf-8"))
                                or {}
                            )
                            slice_set = set(slice_cids)
                            qa_err_count = sum(
                                1
                                for f in (qa_rep_d.get("findings") or [])
                                if isinstance(f, dict)
                                and str(f.get("severity") or "").lower() == "error"
                                and int(f.get("chapter_id", -1)) in slice_set
                            )
                        tok_e2, unk_e2, sec_e2 = _read_orchestrator_run_telemetry(
                            br_e, rid_e2, wall_fallback=wall_e2
                        )
                        h_texts = _load_branch_translations(br_e, slice_cids)
                        tok_e = tok_e1 + tok_e2
                        unk_e = unk_e1 + unk_e2
                        sec_e = sec_e1 + sec_e2
                    for cid in slice_cids:
                        _save_private(
                            private_dir, f"{skey}/L/ch-{cid:04d}.txt", l_texts[cid]
                        )
                        _save_private(
                            private_dir, f"{skey}/H/ch-{cid:04d}.txt", h_texts[cid]
                        )
                    s_state.update(
                        easy_done=True,
                        tok_e=tok_e,
                        unk_e=unk_e,
                        sec_e=sec_e,
                        qa_errors=qa_err_count,
                    )
                    atomic_write_text(
                        ckpt_path, json.dumps(per_slice, indent=2, sort_keys=True)
                    )
            else:
                if not a_texts or not l0_texts or not l_texts or not h_texts:
                    tok_a = unk_a = tok_e = unk_e = 0
                    sec_a = sec_l0 = sec_e = 0.0
                    for cid, raw in chapters:
                        vi_a, u_a, el_a = agy_call(
                            f"Dịch chương {cid}:\n\n{raw}",
                            model=models["translation"],
                            phase=f"A_ch{cid}",
                        )
                        a_texts[cid] = vi_a
                        t_a = inclusive_tokens(u_a)
                        if t_a is None:
                            unk_a += 1
                        else:
                            tok_a += t_a
                        sec_a += el_a

                        t0 = time.monotonic()
                        r_l0 = local.translate_text(
                            chapter_id=cid,
                            style_data=style,
                            glossary_context_text="",
                            prev_tail_text="",
                            raw_text=raw,
                        )
                        sec_l0 += max(0.01, time.monotonic() - t0)
                        l0_texts[cid] = normalize_cjk_punctuation(r_l0.content)

                        t0 = time.monotonic()
                        r_e = local._chat_complete(  # noqa: SLF001
                            [{"role": "user", "content": raw}]
                        )
                        sec_e += max(0.01, time.monotonic() - t0)
                        l_texts[cid] = normalize_cjk_punctuation(r_e.content)
                        h_texts[cid] = l_texts[cid]

                    _, u_qa, el_qa = agy_call(
                        f"QA batch {skey}",
                        model=models["escalation"],
                        phase=f"final_qa_batch_{skey}_1",
                    )
                    t_q = inclusive_tokens(u_qa)
                    if t_q is None:
                        unk_e += 1
                    else:
                        tok_e += t_q
                    sec_e += el_qa

                    for cid in slice_cids:
                        _save_private(
                            private_dir, f"{skey}/A/ch-{cid:04d}.txt", a_texts[cid]
                        )
                        _save_private(
                            private_dir, f"{skey}/L0/ch-{cid:04d}.txt", l0_texts[cid]
                        )
                        _save_private(
                            private_dir, f"{skey}/L/ch-{cid:04d}.txt", l_texts[cid]
                        )
                        _save_private(
                            private_dir, f"{skey}/H/ch-{cid:04d}.txt", h_texts[cid]
                        )
                    s_state.update(
                        a_done=True,
                        l0_done=True,
                        easy_done=True,
                        tok_a=tok_a,
                        unk_a=unk_a,
                        sec_a=sec_a,
                        sec_l0=sec_l0,
                        tok_e=tok_e,
                        unk_e=unk_e,
                        sec_e=sec_e,
                        qa_errors=0,
                    )
                    atomic_write_text(
                        ckpt_path, json.dumps(per_slice, indent=2, sort_keys=True)
                    )

            chapter_grades: dict[str, Any] = dict(s_state.get("chapters") or {})
            for cid, raw in chapters:
                if str(cid) in chapter_grades:
                    continue
                seed = int(
                    sha256(f"{seed_prefix}-{skey}-{cid}".encode()).hexdigest(), 16
                ) % (2**31)
                graded = _grade_single_blind(
                    cid,
                    raw,
                    s_labels[cid],
                    {
                        "L0": l0_texts[cid],
                        "A": a_texts[cid],
                        "L": l_texts[cid],
                        "H": h_texts[cid],
                    },
                    agy_call=agy_call,
                    first_model=models["escalation"],
                    second_model=models["global"],
                    judge_model=models["global"],
                    seed=seed,
                    glossary_text=_format_glossary_text(locked_terms, raw),
                )
                chapter_grades[str(cid)] = {
                    "label": s_labels[cid],
                    "brackets_ok": _check_brackets_ok(raw, h_texts[cid]),
                    "grades": graded,
                }
                s_state["chapters"] = chapter_grades
                atomic_write_text(
                    ckpt_path, json.dumps(per_slice, indent=2, sort_keys=True)
                )

            s_state["complete"] = True
            atomic_write_text(
                ckpt_path, json.dumps(per_slice, indent=2, sort_keys=True)
            )
    finally:
        if started_by_run:
            try:
                mgr.stop()
                server_stopped = True
            except Exception:
                server_stopped = False
    return per_slice, started_by_run, (server_stopped if started_by_run else True)


def _summarize_slice_subset(
    slice_rows: list[dict[str, Any]],
    *,
    expected_chapters: int,
    router_choice: str = "hybrid",
) -> dict[str, Any]:
    a_scores: list[float] = []
    l_scores: list[float] = []
    h_scores: list[float] = []
    l0_scores: list[float] = []
    errors = agy_errors = failed_notes = brackets_failed = qa_errors = 0
    tot_cjk = tot_tok_a = tot_tok_e = tot_unk_e = 0
    tot_sec_l0 = tot_sec_e = 0.0
    ch_count = 0
    incomplete = False
    for row in slice_rows:
        tot_cjk += int(row.get("cjk", 0))
        tot_tok_a += int(row.get("tok_a", 0))
        tot_tok_e += int(row.get("tok_e", 0))
        tot_unk_e += int(row.get("unk_e", 0))
        tot_sec_l0 += float(row.get("sec_l0", 0.0))
        tot_sec_e += float(row.get("sec_e", 0.0))
        qa_errors += int(row.get("qa_errors", 0))
        for _cid_s, c_obj in sorted((row.get("chapters") or {}).items()):
            ch_count += 1
            lbl = c_obj.get("label", "prose")
            gs = c_obj.get("grades") or {}
            if lbl == "author_note":
                gh = gs.get("H") or {}
                if gh.get("status") != "note_checked" or not gh.get("note_passed"):
                    failed_notes += 1
                continue
            ga_obj = gs.get("A") or {}
            gl_obj = gs.get("L") or {}
            gh_obj = gs.get("H") or {}
            gl0_obj = gs.get("L0") or {}
            if (
                ga_obj.get("score") is None
                or gl_obj.get("score") is None
                or gh_obj.get("score") is None
            ):
                incomplete = True
            else:
                a_scores.append(float(ga_obj["score"]))
                l_scores.append(float(gl_obj["score"]))
                h_scores.append(float(gh_obj["score"]))
                if gl0_obj.get("score") is not None:
                    l0_scores.append(float(gl0_obj["score"]))
            errors += int(gh_obj.get("errors", 0))
            agy_errors += int(ga_obj.get("errors", 0))
            if gh_obj.get("brackets_ok") is False or c_obj.get("brackets_ok") is False:
                brackets_failed += 1

    cost_ratio = ratio_of_sums([float(tot_tok_e)], [float(max(1, tot_tok_a))])
    l0_speed = tot_cjk / max(0.001, tot_sec_l0)
    e_speed = tot_cjk / max(0.001, tot_sec_e)
    is_complete = (not incomplete) and ch_count == expected_chapters
    return {
        "router_choice": router_choice,
        "local": fmean(l_scores) if l_scores else None,
        "hybrid": fmean(h_scores) if h_scores else None,
        "agy": fmean(a_scores) if a_scores else None,
        "L0_mean": fmean(l0_scores) if l0_scores else None,
        "cost_ratio": cost_ratio,
        "throughput_ratio": e_speed / max(0.001, l0_speed),
        "errors": errors,
        "agy_errors": agy_errors,
        "failed_notes": failed_notes,
        "qa_errors": qa_errors,
        "brackets_failed": brackets_failed,
        "complete": is_complete,
        "local_status": "ok" if is_complete else "not_measured",
        "unknown_usage": tot_unk_e,
        "total_tokens": tot_tok_e,
        "agy_tokens": tot_tok_a,
        "active_seconds": round(tot_sec_e, 2),
        "l0_active_seconds": round(tot_sec_l0, 2),
    }


def run_eval_and_cross(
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
    suite_name: str = "v2120",
) -> dict[str, Any]:
    """Run Task 27 eval (15) + cross (15) with pre-score router decisions and per-book gating."""
    out_root = Path(root)
    locks = _load_locks_file(out_root)
    require_open("eval", locks)
    require_open("cross", locks)

    cal_data = json.loads((out_root / "calibration.json").read_text(encoding="utf-8"))
    llama_cfg = _load_llama_settings(env_file)
    models = _load_agy_models(env_file)
    guard = quota_guard or UltraQuotaGuard(floor_5h=0.10, floor_weekly=0.10)
    eval_dir = out_root / "eval"
    scratch_ws = eval_dir / "scratch"
    scratch_ws.mkdir(parents=True, exist_ok=True)

    mgr = llama_manager or LlamaServerManager(
        base_url=llama_cfg["base_url"],
        llama_bin=llama_cfg["llama_bin"],
        llama_model=llama_cfg["llama_model"],
        llama_mtp_model=llama_cfg["llama_mtp_model"],
        llama_lora=llama_cfg["llama_lora"],
        n_cpu_moe=llama_cfg["n_cpu_moe"],
        ctx_size=16384,
        autostart=True,
        log_path=eval_dir / "llama-server.log",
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
        _enforce_benchmark_quota(guard, model)
        return _default_agy_call(
            agy,
            scratch_ws,
            prompt,
            model=model,
            phase=phase,
            timeout_seconds=timeout_seconds,
        )

    eval_specs = [s for s in suite(suite_name) if s["group"] == "eval"]
    cross_specs = [s for s in suite(suite_name) if s["group"] == "cross"]
    all_specs = [*eval_specs, *cross_specs]

    use_orchestrator = agy_call_override is None and llama_runner is None
    probe_started_by_run = False
    probe_server_stopped = True
    try:
        # Pre-score router decisions BEFORE any slice generation or blind grading
        by_book: dict[str, list[dict[str, Any]]] = {}
        for s in all_specs:
            by_book.setdefault(s["book"], []).append(s)
        rd_path = out_root / "router_decisions.json"
        router_decisions: dict[str, dict[str, Any]] = (
            json.loads(rd_path.read_text(encoding="utf-8")) if rd_path.is_file() else {}
        )
        pending_books = [b for b in by_book if b not in router_decisions]
        if (
            suite_name in ("v2130", "v2131")
            and use_orchestrator
            and pending_books
            and not mgr.is_healthy()
        ):
            mgr.start()
            probe_started_by_run = bool(getattr(mgr, "owned_process", True))
        for book, b_specs in by_book.items():
            if book not in router_decisions:
                router_decisions[book] = _decide_book_route(
                    books,
                    book,
                    b_specs,
                    anchors=cal_data.get("anchors"),
                    locks=locks,
                    agy_call=_agy_call,
                    local=local,
                    models=models,
                    suite_name=suite_name,
                    out_root=out_root,
                    use_orchestrator=use_orchestrator,
                    llama_cfg=llama_cfg,
                )
        atomic_write_text(
            rd_path, json.dumps(router_decisions, indent=2, sort_keys=True)
        )

        per_slice, stage_started, stage_stopped = _run_slices_stage(
            stage_dir=eval_dir,
            specs=all_specs,
            books=books,
            locks=locks,
            models=models,
            llama_cfg=llama_cfg,
            mgr=mgr,
            local=local,
            agy_call=_agy_call,
            use_orchestrator=use_orchestrator,
            seed_prefix="v2120-eval",
            suite_name=suite_name,
        )
    finally:
        if probe_started_by_run:
            try:
                mgr.stop()
                probe_server_stopped = True
            except Exception:
                probe_server_stopped = False
    started_by_run = probe_started_by_run or stage_started
    server_stopped = probe_server_stopped and stage_stopped

    eval_rows = [per_slice[s["key"]] for s in eval_specs]
    eval_metrics = _summarize_slice_subset(
        eval_rows,
        expected_chapters=15,
        router_choice=router_decisions[GOU_ZAI]["router_choice"],
    )
    eval_metrics["commit_sha"] = _git_head_sha()
    eval_metrics["completed_at"] = datetime.now(UTC).isoformat()
    atomic_write_text(
        out_root / "eval_metrics.json",
        json.dumps(eval_metrics, indent=2, sort_keys=True),
    )

    cross_books_metrics: dict[str, dict[str, Any]] = {}
    for s in cross_specs:
        b = s["book"]
        cross_books_metrics[b] = _summarize_slice_subset(
            [per_slice[s["key"]]],
            expected_chapters=5,
            router_choice=router_decisions[b]["router_choice"],
        )
    cross_metrics = {
        "books": cross_books_metrics,
        "commit_sha": _git_head_sha(),
        "completed_at": datetime.now(UTC).isoformat(),
    }
    atomic_write_text(
        out_root / "cross_metrics.json",
        json.dumps(cross_metrics, indent=2, sort_keys=True),
    )

    gm_path = out_root / "group_metrics.json"
    gm = json.loads(gm_path.read_text(encoding="utf-8")) if gm_path.is_file() else {}
    gm["eval"] = eval_metrics
    gm["cross"] = cross_metrics
    atomic_write_text(gm_path, json.dumps(gm, indent=2, sort_keys=True))

    dec = release_decision(gm)
    if dec["main_45_pass"]:
        locks["continuous_open"] = True
        atomic_write_text(
            out_root / "locks.json", json.dumps(locks, indent=2, sort_keys=True)
        )

    return {
        "eval": eval_metrics,
        "cross": cross_metrics,
        "router_decisions": router_decisions,
        "decision": dec,
        "server_started_by_run": started_by_run,
        "server_stopped": server_stopped,
    }


def run_continuous_40(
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
    suite_name: str = "v2120",
) -> dict[str, Any]:
    """Run Task 27 continuous 40-chapter acceptance (1100..1139) after main 45 passes."""
    out_root = Path(root)
    locks = _load_locks_file(out_root)
    if not (locks.get("continuous_open") is True and locks.get("freeze_digest")):
        raise PermissionError(
            "continuous 40-chapter set is sealed until main 45 passes"
        )

    sealed_book, sealed_lo, sealed_hi = SEALED_CONTINUOUS_RANGE
    man_path = out_root / "manifest.json"
    if man_path.is_file():
        man = json.loads(man_path.read_text(encoding="utf-8"))
        expected_digest = man.get("sealed_continuous_meta_digest")
        st_raw = (
            yaml.safe_load(
                (Path(books) / sealed_book / "state.yaml").read_text(encoding="utf-8")
            )
            or {}
        )
        st_by_id = {int(r["chapter_id"]): r for r in (st_raw.get("chapters") or [])}
        actual_hashes = {
            cid: (st_by_id.get(cid, {}).get("raw") or {}).get("sha256")
            for cid in range(sealed_lo, sealed_hi + 1)
        }
        if expected_digest and digest(actual_hashes) != expected_digest:
            raise ValueError("sealed continuous metadata digest mismatch")

    llama_cfg = _load_llama_settings(env_file)
    models = _load_agy_models(env_file)
    guard = quota_guard or UltraQuotaGuard(floor_5h=0.10, floor_weekly=0.10)
    cont_dir = out_root / "continuous"
    scratch_ws = cont_dir / "scratch"
    scratch_ws.mkdir(parents=True, exist_ok=True)

    mgr = llama_manager or LlamaServerManager(
        base_url=llama_cfg["base_url"],
        llama_bin=llama_cfg["llama_bin"],
        llama_model=llama_cfg["llama_model"],
        llama_mtp_model=llama_cfg["llama_mtp_model"],
        llama_lora=llama_cfg["llama_lora"],
        n_cpu_moe=llama_cfg["n_cpu_moe"],
        ctx_size=16384,
        autostart=True,
        log_path=cont_dir / "llama-server.log",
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
        _enforce_benchmark_quota(guard, model)
        return _default_agy_call(
            agy,
            scratch_ws,
            prompt,
            model=model,
            phase=phase,
            timeout_seconds=timeout_seconds,
        )

    cont_spec = next(s for s in suite(suite_name) if s["group"] == "continuous")
    # Seal source-only labels BEFORE opening continuous reads for generation
    cat_raw = (
        yaml.safe_load(
            (Path(books) / sealed_book / "chapters.yaml").read_text(encoding="utf-8")
        )
        or {}
    )
    cat_by_id = {int(e["chapter_id"]): e for e in (cat_raw.get("chapters") or [])}
    lbl_file = cont_dir / "private" / "continuous-labels.json"
    sealed_labels: dict[int, str] = (
        {int(k): v for k, v in json.loads(lbl_file.read_text(encoding="utf-8")).items()}
        if lbl_file.is_file()
        else {}
    )
    for cid in range(sealed_lo, sealed_hi + 1):
        if cid not in sealed_labels:
            raw_txt = (
                Path(books) / sealed_book / "raw" / str(cat_by_id[cid]["raw_filename"])
            ).read_text(encoding="utf-8")
            lbl, _u, _e = _label_source_chapter(
                cid, raw_txt, agy_call=_agy_call, model=models["escalation"]
            )
            sealed_labels[cid] = lbl
    _save_private(
        cont_dir / "private",
        "continuous-labels.json",
        json.dumps({str(k): v for k, v in sorted(sealed_labels.items())}, indent=2),
    )
    locks["continuous_labels_sealed"] = True
    atomic_write_text(
        out_root / "locks.json", json.dumps(locks, indent=2, sort_keys=True)
    )
    require_open("continuous", locks)

    use_orchestrator = agy_call_override is None and llama_runner is None
    per_slice, started_by_run, server_stopped = _run_slices_stage(
        stage_dir=cont_dir,
        specs=[cont_spec],
        books=books,
        locks=locks,
        models=models,
        llama_cfg=llama_cfg,
        mgr=mgr,
        local=local,
        agy_call=_agy_call,
        use_orchestrator=use_orchestrator,
        seed_prefix="v2120-continuous",
        presealed_labels={cont_spec["key"]: sealed_labels},
        suite_name=suite_name,
    )
    cont_metrics = _summarize_slice_subset(
        [per_slice[cont_spec["key"]]],
        expected_chapters=40,
        router_choice="hybrid",
    )
    cont_metrics["commit_sha"] = _git_head_sha()
    cont_metrics["completed_at"] = datetime.now(UTC).isoformat()
    cont_metrics["server_started_by_run"] = started_by_run
    cont_metrics["server_stopped"] = server_stopped
    atomic_write_text(
        out_root / "continuous_metrics.json",
        json.dumps(cont_metrics, indent=2, sort_keys=True),
    )

    gm_path = out_root / "group_metrics.json"
    gm = json.loads(gm_path.read_text(encoding="utf-8")) if gm_path.is_file() else {}
    gm["continuous"] = cont_metrics
    atomic_write_text(gm_path, json.dumps(gm, indent=2, sort_keys=True))
    return cont_metrics
