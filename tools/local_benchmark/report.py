from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import random
import re
import string
from typing import Any

from dich_truyen_agent.models import ChapterCatalog
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from dich_truyen_agent.storage import atomic_write_text, load_yaml_model
from tools.local_benchmark.config import DEFAULT_RUNS_ROOT, REPO_ROOT, BenchmarkConfig
from tools.local_benchmark.runner import ModelBenchmarkResult

RUBRIC_WEIGHTS: dict[str, float] = {
    "semantic_fidelity": 0.25,
    "vietnamese_fluency": 0.25,
    "xianxia_register": 0.20,
    "pronoun_consistency": 0.15,
    "grammar_typography": 0.15,
}

_FENCED_JSON_RE = re.compile(
    r"```(?:json)?\s*\r?\n?(.*?)\r?\n?```", re.DOTALL | re.IGNORECASE
)
_QUOTE_RE = re.compile(r'[“"「『]')


def compute_weighted_score(criteria: dict[str, Any]) -> float:
    """Compute weighted 1..10 score using the 5-criterion rubric."""
    total = 0.0
    for key, weight in RUBRIC_WEIGHTS.items():
        total += float(criteria.get(key) or 0.0) * weight
    return round(total, 2)


def evaluate_decision_gate(
    *,
    attempt_1_pass_rate: float,
    avg_wall_seconds: float,
    blind_score: float | None,
    delta_vs_agy: float | None,
) -> str:
    """Deterministic decision gate: evaluate REJECT first, then PASS, else CONDITIONAL."""
    if blind_score is None or delta_vs_agy is None:
        return "PENDING_BLIND_JUDGE"
    if attempt_1_pass_rate < 0.60 or delta_vs_agy > 1.5:
        return "REJECT"
    if (
        attempt_1_pass_rate >= 0.80
        and blind_score >= 7.5
        and delta_vs_agy <= 1.0
        and avg_wall_seconds <= 240.0
    ):
        return "PASS"
    return "CONDITIONAL"


def _load_results(run_dir: Path) -> list[ModelBenchmarkResult]:
    results: list[ModelBenchmarkResult] = []
    if not run_dir.is_dir():
        return results
    for child in sorted(run_dir.iterdir()):
        res_file = child / "benchmark-result.json"
        if res_file.is_file():
            results.append(
                ModelBenchmarkResult.model_validate_json(
                    res_file.read_text(encoding="utf-8")
                )
            )
    return results


def _split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]


def _pick_excerpt_window(paragraphs: list[str], mode: str) -> tuple[int, int]:
    if not paragraphs:
        return (0, 0)
    if mode == "opening":
        return (0, min(5, len(paragraphs)))
    win = min(6, len(paragraphs))
    best_start = 0
    best_score = -1
    for start in range(0, len(paragraphs) - win + 1):
        window = paragraphs[start : start + win]
        joined = "\n\n".join(window)
        if mode == "dialogue":
            score = len(_QUOTE_RE.findall(joined))
        else:
            score = len(joined)
        if score > best_score:
            best_score = score
            best_start = start
    return (best_start, best_start + win)


def _read_candidate_chapter(
    result: ModelBenchmarkResult,
    chapter_id: int,
) -> tuple[str, bool]:
    rec = next((c for c in result.chapters if c.chapter_id == chapter_id), None)
    if rec is None:
        return "", False
    if rec.attempt_1_passed and rec.output_path and Path(rec.output_path).is_file():
        return Path(rec.output_path).read_text(encoding="utf-8"), False
    if rec.failed_draft_path and Path(rec.failed_draft_path).is_file():
        return Path(rec.failed_draft_path).read_text(encoding="utf-8"), True
    return "", False


def _select_excerpt_specs(
    config: BenchmarkConfig,
) -> list[tuple[str, int, str]]:
    available = list(range(config.start_chapter, config.end_chapter + 1))
    ch_open = available[0]
    ch_dialogue = 6 if 6 in available else available[min(1, len(available) - 1)]
    ch_action = 7 if 7 in available else available[-1]
    return [
        ("Mở chương / Tả cảnh", ch_open, "opening"),
        ("Hội thoại / Xưng hô", ch_dialogue, "dialogue"),
        ("Hành động / Cao trào", ch_action, "action"),
    ]


def _collect_excerpts_data(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path,
) -> tuple[list[dict[str, Any]], list[ModelBenchmarkResult]]:
    source_dir = Path(config.source_book)
    if not source_dir.is_absolute():
        source_dir = (REPO_ROOT / source_dir).resolve()
    catalog = load_yaml_model(source_dir / "chapters.yaml", ChapterCatalog)
    by_id = {ch.chapter_id: ch for ch in catalog.chapters}
    results = [r for r in _load_results(runs_root / run_id) if r.status == "completed"]

    excerpts: list[dict[str, Any]] = []
    for label, ch_id, mode in _select_excerpt_specs(config):
        entry = by_id[ch_id]
        raw_paras = _split_paragraphs(
            (source_dir / "raw" / entry.raw_filename).read_text(encoding="utf-8")
        )
        base_paras = _split_paragraphs(
            (source_dir / "translations" / entry.translation_filename).read_text(
                encoding="utf-8"
            )
        )
        start, end = _pick_excerpt_window(base_paras, mode)
        raw_start, raw_end = _pick_excerpt_window(raw_paras, mode)
        cand_texts: dict[str, str] = {
            "agy_baseline": "\n\n".join(base_paras[start:end])
        }
        for res in results:
            text, is_failed = _read_candidate_chapter(res, ch_id)
            paras = _split_paragraphs(text)
            excerpt = "\n\n".join(paras[start:end]) if paras else "(trống)"
            if is_failed:
                excerpt = f"[FAILED-DRAFT]\n{excerpt}"
            cand_texts[res.model_key] = excerpt
        excerpts.append(
            {
                "label": label,
                "chapter_id": ch_id,
                "mode": mode,
                "raw": "\n\n".join(raw_paras[raw_start:raw_end]),
                "candidates": cand_texts,
            }
        )
    return excerpts, results


def extract_parallel_excerpts(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
) -> Path:
    """Write 3 parallel representative excerpts to `.tmp/local-benchmark/<run_id>/excerpts.md`."""
    excerpts, _ = _collect_excerpts_data(
        config=config, run_id=run_id, runs_root=runs_root
    )
    lines = [f"# Parallel Excerpts — Run `{run_id}`", ""]
    for idx, ex in enumerate(excerpts, start=1):
        lines.append(f"## Excerpt {idx}: {ex['label']} (`Ch.{ex['chapter_id']}`)")
        lines.append("")
        lines.append("### Raw (Chinese)")
        lines.append("")
        lines.append(ex["raw"])
        lines.append("")
        for key, text in ex["candidates"].items():
            lines.append(f"### `{key}`")
            lines.append("")
            lines.append(text)
            lines.append("")
    out_path = runs_root / run_id / "excerpts.md"
    atomic_write_text(out_path, "\n".join(lines).strip() + "\n")
    return out_path


def prepare_blind_judge_bundle(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    seed: int = 20261224,
) -> Path:
    """Create anonymized Candidate A..F files, blind-key.json, and judge-prompt.md."""
    excerpts, results = _collect_excerpts_data(
        config=config, run_id=run_id, runs_root=runs_root
    )
    blind_dir = runs_root / run_id / "blind-judge"
    blind_dir.mkdir(parents=True, exist_ok=True)

    names = ["agy_baseline"] + [r.model_key for r in results]
    rng = random.Random(seed)
    rng.shuffle(names)

    mapping: dict[str, str] = {}
    for idx, name in enumerate(names):
        label = string.ascii_uppercase[idx]
        mapping[label] = name
        cand_lines = [f"# Candidate {label}", ""]
        for ex_idx, ex in enumerate(excerpts, start=1):
            cand_lines.append(
                f"## Excerpt {ex_idx}: {ex['label']} (`Ch.{ex['chapter_id']}`)"
            )
            cand_lines.append("")
            cand_lines.append(ex["candidates"].get(name, "(thiếu dữ liệu)"))
            cand_lines.append("")
        atomic_write_text(
            blind_dir / f"candidate_{label}.md",
            "\n".join(cand_lines).strip() + "\n",
        )

    atomic_write_text(
        blind_dir / "raw_excerpts.md",
        "\n\n".join(
            f"## Excerpt {i}: {ex['label']} (`Ch.{ex['chapter_id']}`)\n\n{ex['raw']}"
            for i, ex in enumerate(excerpts, start=1)
        )
        + "\n",
    )
    atomic_write_text(
        blind_dir / "blind-key.json",
        json.dumps({"seed": seed, "mapping": mapping}, indent=2, ensure_ascii=False),
    )

    labels = list(mapping.keys())
    prompt_lines = [
        "Bạn là chuyên gia thẩm định bản dịch tiểu thuyết tiên hiệp Trung-Việt độc lập.",
        "Hãy đọc `raw_excerpts.md` và tất cả các file ẩn danh: "
        + ", ".join(f"`candidate_{lbl}.md`" for lbl in labels)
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
    atomic_write_text(blind_dir / "judge-prompt.md", "\n".join(prompt_lines) + "\n")
    return blind_dir


def run_blind_judge(
    *,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    judge_model: str = "gemini-4-neon-medium",
    runner: AgyRunner | None = None,
) -> Path:
    """Opt-in call to `agy` to score the anonymized blind-judge bundle."""
    blind_dir = runs_root / run_id / "blind-judge"
    prompt_path = blind_dir / "judge-prompt.md"
    if not prompt_path.is_file():
        raise FileNotFoundError(
            f"Blind judge bundle missing ({prompt_path}). Run `report --prepare-blind-judge` first."
        )
    agy = runner or AgyRunner()
    prompt = prompt_path.read_text(encoding="utf-8")
    res = agy.run_phase(
        phase="blind_judge",
        workspace=blind_dir,
        prompt=prompt,
        model=judge_model,
    )
    raw_out = (
        res.stdout_path.read_text(encoding="utf-8") if res.stdout_path.is_file() else ""
    )
    match = _FENCED_JSON_RE.search(raw_out)
    json_text = match.group(1).strip() if match else raw_out.strip()
    parsed = json.loads(json_text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("scores"), dict):
        raise ValueError("Judge output JSON missing top-level 'scores' object.")
    scores_path = blind_dir / "blind-scores.json"
    atomic_write_text(scores_path, json.dumps(parsed, indent=2, ensure_ascii=False))
    return scores_path


def generate_markdown_report(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    output_path: Path | None = None,
) -> Path:
    """Generate final Tier 1 + optional Tier 2 Markdown benchmark report."""
    run_dir = runs_root / run_id
    results = _load_results(run_dir)
    if output_path is None:
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        output_path = (
            REPO_ROOT
            / "docs"
            / "benchmarks"
            / f"{today}-local-llm-shortlist-kiem-lai.md"
        )

    decoded_scores: dict[str, tuple[float, dict[str, Any]]] = {}
    blind_dir = run_dir / "blind-judge"
    key_path = blind_dir / "blind-key.json"
    scores_path = blind_dir / "blind-scores.json"
    if key_path.is_file() and scores_path.is_file():
        key_data = json.loads(key_path.read_text(encoding="utf-8"))
        scores_data = json.loads(scores_path.read_text(encoding="utf-8"))
        mapping = key_data.get("mapping") or {}
        raw_scores = scores_data.get("scores") or {}
        for label, model_name in mapping.items():
            if label in raw_scores and isinstance(raw_scores[label], dict):
                crit = raw_scores[label]
                decoded_scores[model_name] = (compute_weighted_score(crit), crit)

    agy_anchor_score = (
        decoded_scores["agy_baseline"][0] if "agy_baseline" in decoded_scores else None
    )
    blind_judge_summary = (
        f"Đã chấm (`agy_baseline` = `{agy_anchor_score:.2f}`)"
        if agy_anchor_score is not None
        else "PENDING_BLIND_JUDGE"
    )

    lines = [
        f"# Benchmark Shortlist Local LLM — `books/kiem-lai` (`Ch.{config.start_chapter}..{config.end_chapter}`)",
        "",
        f"- **Run ID:** `{run_id}`",
        f"- **Nguồn:** `{config.source_book}` (`Ch.{config.start_chapter}..{config.end_chapter}`)",
        f"- **Blind Judge:** {blind_judge_summary}",
        "",
        "## 1. Bảng tổng hợp Tier 1 & Phán quyết",
        "",
        "| Model | Adapter | Status | Attempt-1 Pass | Est. Quota Saved | Avg s/ch | Est. min/100ch | tok/s | CJK Res | Glossary Conflicts | Pronoun Warn | VRAM Peak (MB) | RAM Peak (GB) | Blind Score | Delta vs agy | Verdict |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]

    for res in results:
        if res.status != "completed":
            lines.append(
                f"| `{res.display_name}` | `{res.adapter}` | `{res.status}` | — | — | — | — | — | — | — | — | — | — | — | — | — |"
            )
            continue
        b_score = (
            decoded_scores[res.model_key][0]
            if res.model_key in decoded_scores
            else None
        )
        delta = (
            round(agy_anchor_score - b_score, 2)
            if (agy_anchor_score is not None and b_score is not None)
            else None
        )
        verdict = evaluate_decision_gate(
            attempt_1_pass_rate=res.attempt_1_pass_rate,
            avg_wall_seconds=res.avg_wall_seconds,
            blind_score=b_score,
            delta_vs_agy=delta,
        )
        vram_str = f"{res.vram_peak_mb:.0f}" if res.vram_peak_mb is not None else "N/A"
        ram_str = f"{res.ram_peak_gb:.1f}" if res.ram_peak_gb is not None else "N/A"
        b_str = f"{b_score:.2f}" if b_score is not None else "N/A"
        d_str = f"{delta:+.2f}" if delta is not None else "N/A"
        lines.append(
            f"| `{res.display_name}` | `{res.adapter}` | `{res.status}` | "
            f"{res.attempt_1_pass_count}/{res.total_chapters} ({res.attempt_1_pass_rate * 100:.0f}%) | "
            f"{res.estimated_agy_quota_savings_pct:.0f}% | "
            f"{res.avg_wall_seconds:.1f} | {res.est_minutes_per_100ch:.1f} | "
            f"{res.avg_decode_tok_per_s:.1f} | {res.cjk_residue_total} | "
            f"{res.glossary_conflict_count} | {res.archaic_modern_pronoun_warnings} | "
            f"{vram_str} | {ram_str} | {b_str} | {d_str} | **{verdict}** |"
        )

    lines.extend(["", "## 2. Chi tiết độ dài & thuật ngữ", ""])
    lines.append(
        "| Model | Avg Expansion Ratio | Baseline Ratio | Thinking Leaked | Curly Quote Warn | Terminal Punct Warn | New Glossary Terms |"
    )
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for res in results:
        if res.status != "completed":
            continue
        gloss_str = (
            "N/A (MT-only)"
            if res.new_glossary_terms_accepted is None
            else str(res.new_glossary_terms_accepted)
        )
        lines.append(
            f"| `{res.display_name}` | {res.avg_expansion_ratio:.2f} | "
            f"{res.avg_baseline_expansion_ratio:.2f} | {res.thinking_leaked_count} | "
            f"{res.curly_quote_warnings} | {res.terminal_punct_warnings} | {gloss_str} |"
        )

    if decoded_scores:
        lines.extend(["", "## 3. Điểm Blind Judge chi tiết (5 tiêu chí)", ""])
        lines.append(
            "| Ứng viên | Ngữ nghĩa (25%) | Độ mượt (25%) | Tiên hiệp (20%) | Xưng hô (15%) | Ngữ pháp (15%) | Tổng | Nhận xét |"
        )
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |")
        for name, (weighted, crit) in sorted(
            decoded_scores.items(), key=lambda kv: kv[1][0], reverse=True
        ):
            comment = (
                str(crit.get("comment") or "").replace("|", "/").replace("\n", " ")
            )
            lines.append(
                f"| `{name}` | {crit.get('semantic_fidelity', 0)} | "
                f"{crit.get('vietnamese_fluency', 0)} | {crit.get('xianxia_register', 0)} | "
                f"{crit.get('pronoun_consistency', 0)} | {crit.get('grammar_typography', 0)} | "
                f"**{weighted:.2f}** | {comment} |"
            )

    atomic_write_text(output_path, "\n".join(lines).strip() + "\n")
    return output_path
