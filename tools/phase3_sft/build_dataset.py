from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Sequence
import hashlib
import json
from pathlib import Path
import random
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
    _load_glossary,
    _rejected_aliases_by_term,
)
from dich_truyen_agent.models import (  # noqa: E402
    BookState,
    ChapterCatalog,
    GlossaryConflictReport,
    StageStatus,
)
from dich_truyen_agent.orchestrator.hybrid import (  # noqa: E402
    _format_local_glossary_compact,
)
from dich_truyen_agent.orchestrator.hybrid_quality import (  # noqa: E402
    FOREIGN_EAST_ASIAN_RE,
    split_chapter_into_semantic_chunks,
    verify_chunk_translation,
)
from dich_truyen_agent.orchestrator.runners.llama_server import (  # noqa: E402
    _estimate_prompt_tokens,
)
from dich_truyen_agent.orchestrator.session_budget import (  # noqa: E402
    count_cjk_chars,
)
from dich_truyen_agent.paths import workspace_paths  # noqa: E402
from dich_truyen_agent.storage import (  # noqa: E402
    atomic_write_text,
    load_yaml_model,
)
from tools.phase3_sft import (  # noqa: E402
    DEFAULT_DATASET_DIR,
    MAX_SAMPLE_EST_TOKENS,
    PHASE3_SEED,
    REPO_ROOT,
)
from tools.phase3_sft.aligner import (  # noqa: E402
    align_chunks_to_vi_paragraphs,
    extract_vi_header_and_body_paras,
    filter_aligned_chunk,
)
from tools.phase3_sft.glossary_slice import (  # noqa: E402
    apply_leaf_glossary_dropout,
    build_v2112_translate_messages,
    slice_sft_glossary,
)
from tools.phase3_sft.holdout import (  # noqa: E402
    EXCLUDED_BOOKS,
    HOLDOUT_RANGES,
    assert_no_holdout_leak,
    is_holdout_chapter,
    split_train_val_by_chapter,
)
from tools.phase3_sft.repair_synth import synthesize_repair_samples  # noqa: E402

SINGLE_SHOT_BOOKS: tuple[str, ...] = (
    "khai-cuc-hoang-co-thanh-the",
    "kiem-dao-de-nhat-tien",
    "tien-cong-khai-vat",
    "van-co-de-nhat-than",
    "gou-zai-chu-sheng-mo-men-dang-ren-cai",
)
KIEM_LAI_SLUG = "kiem-lai"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_book_bundle(
    book_dir: Path,
) -> tuple[
    ChapterCatalog,
    set[int],
    dict[str, Any],
    dict[str, Any],
    dict[str, list[str]],
]:
    paths = workspace_paths(book_dir.parent, book_dir.name)
    catalog = load_yaml_model(paths.chapters, ChapterCatalog)
    state = (
        load_yaml_model(paths.state, BookState)
        if paths.state.is_file()
        else BookState()
    )
    completed_ids = {
        ch.chapter_id
        for ch in state.chapters
        if ch.translation.status is StageStatus.COMPLETED
    }
    style_data = (
        yaml.safe_load(paths.style.read_text(encoding="utf-8"))
        if paths.style.is_file()
        else {"name": "tien_hiep", "tone": "cổ phong"}
    ) or {"name": "tien_hiep", "tone": "cổ phong"}
    glossary = _load_glossary(paths)
    conflict_report = (
        load_yaml_model(paths.glossary_conflicts, GlossaryConflictReport)
        if paths.glossary_conflicts.is_file()
        else GlossaryConflictReport(conflicts=[])
    )
    aliases = _rejected_aliases_by_term(glossary, conflict_report)
    return catalog, completed_ids, style_data, glossary.terms, aliases


def _evenly_subsample(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    if len(items) <= limit:
        return items
    step = (len(items) - 1) / max(1, limit - 1)
    idxs = sorted({round(i * step) for i in range(limit)})
    return [items[i] for i in idxs]


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


def build_phase3_dataset(
    *,
    books_dir: Path,
    out_dir: Path,
    single_shot_target: int = 1200,
    kiem_lai_target: int = 1200,
    repair_target: int = 120,
    val_target: int = 100,
    dropout_rate: float = 0.15,
    empty_prev_tail_prob: float = 0.20,
    max_est_tokens: int = MAX_SAMPLE_EST_TOKENS,
    sft_chunk_target_cjk: int = 2000,
    seed: int = PHASE3_SEED,
) -> dict[str, Any]:
    """Build train.jsonl, val.jsonl, and manifest.json strictly read-only from books_dir."""
    rng = random.Random(seed)
    reject_counts: Counter[str] = Counter()
    single_short: list[dict[str, Any]] = []
    single_main: list[dict[str, Any]] = []
    repair_pool: list[dict[str, Any]] = []

    for slug in SINGLE_SHOT_BOOKS:
        if slug in EXCLUDED_BOOKS:
            continue
        book_dir = books_dir / slug
        if not (book_dir / "chapters.yaml").is_file():
            continue
        catalog, completed_ids, style_data, terms, aliases = _load_book_bundle(book_dir)
        by_id = {ch.chapter_id: ch for ch in catalog.chapters}
        for ch in sorted(catalog.chapters, key=lambda c: c.chapter_id):
            if ch.chapter_id not in completed_ids:
                continue
            if is_holdout_chapter(slug, ch.chapter_id):
                reject_counts["holdout_excluded"] += 1
                continue
            if not ch.raw_filename or not ch.translation_filename:
                continue
            raw_path = book_dir / "raw" / ch.raw_filename
            tr_path = book_dir / "translations" / ch.translation_filename
            if not raw_path.is_file() or not tr_path.is_file():
                continue
            raw_text = raw_path.read_text(encoding="utf-8")
            vi_text = tr_path.read_text(encoding="utf-8").strip()
            raw_cjk = count_cjk_chars(raw_text)
            if raw_cjk < 800 or raw_cjk > 4000:
                reject_counts["single_cjk_bounds"] += 1
                continue
            if FOREIGN_EAST_ASIAN_RE.search(vi_text):
                reject_counts["foreign_east_asian_residue"] += 1
                continue
            header, body_paras = extract_vi_header_and_body_paras(vi_text)
            if not header or not body_paras:
                reject_counts["bad_header"] += 1
                continue
            ratio = len("\n\n".join(body_paras)) / max(1, raw_cjk)
            if ratio < 2.50 or ratio > 5.80:
                reject_counts["single_ratio_bounds"] += 1
                continue
            ctx_full = slice_sft_glossary(
                chapter_id=ch.chapter_id,
                raw_text=raw_text,
                vi_text=vi_text,
                glossary_terms=terms,
                rejected_aliases=aliases,
            )
            ver = verify_chunk_translation(
                raw_text,
                vi_text,
                ctx_full,
                is_continuation=False,
                chapter_id=ch.chapter_id,
            )
            if (
                not ver.header_ok
                or ver.quote_unbalanced
                or ver.rejected_alias_count > 0
            ):
                reject_counts["single_quality_gate"] += 1
                continue
            ctx_drop, _ = apply_leaf_glossary_dropout(
                ctx_full, raw_text, dropout_rate=dropout_rate, rng=rng
            )
            prev_tail = ""
            prev_src_cid: int | None = None
            prev_entry = by_id.get(ch.chapter_id - 1)
            if (
                prev_entry is not None
                and prev_entry.chapter_id in completed_ids
                and prev_entry.translation_filename
                and not is_holdout_chapter(slug, ch.chapter_id - 1)
                and rng.random() >= empty_prev_tail_prob
            ):
                p_path = book_dir / "translations" / prev_entry.translation_filename
                if p_path.is_file():
                    prev_tail = p_path.read_text(encoding="utf-8")[-2500:]
                    prev_src_cid = ch.chapter_id - 1
            gloss_compact = _format_local_glossary_compact(ctx_drop)
            msgs = build_v2112_translate_messages(
                chapter_id=ch.chapter_id,
                style_data=style_data,
                glossary_context_text=gloss_compact,
                system_glossary_context_text=gloss_compact,
                prev_tail_text=prev_tail,
                raw_text=raw_text,
                is_continuation=False,
            )
            est = _estimate_prompt_tokens(
                msgs[0]["content"] + "\n" + msgs[1]["content"] + "\n" + vi_text
            )
            if est > max_est_tokens:
                raw_chunks = split_chapter_into_semantic_chunks(
                    raw_text, target_cjk=sft_chunk_target_cjk
                )
                aligned = align_chunks_to_vi_paragraphs(
                    chapter_id=ch.chapter_id,
                    raw_chunks=raw_chunks,
                    vi_full_text=vi_text,
                    glossary_terms=terms,
                    prev_chapter_tail=prev_tail,
                )
                if not aligned:
                    reject_counts["single_fallback_alignment_failed"] += 1
                    continue
                target_bucket = (
                    single_main
                    if slug == "gou-zai-chu-sheng-mo-men-dang-ren-cai"
                    else single_short
                )
                for ac in aligned:
                    chunk_ctx_full = slice_sft_glossary(
                        chapter_id=ch.chapter_id,
                        raw_text=ac.raw_text,
                        vi_text=ac.vi_text,
                        glossary_terms=terms,
                        rejected_aliases=aliases,
                    )
                    ok, reason = filter_aligned_chunk(ac, chunk_ctx_full)
                    if not ok:
                        reject_counts[f"single_fallback_{reason}"] += 1
                        continue
                    chunk_ctx_drop, _ = apply_leaf_glossary_dropout(
                        chunk_ctx_full, ac.raw_text, dropout_rate=dropout_rate, rng=rng
                    )
                    chunk_gloss_compact = _format_local_glossary_compact(chunk_ctx_drop)
                    chunk_msgs = build_v2112_translate_messages(
                        chapter_id=ch.chapter_id,
                        style_data=style_data,
                        glossary_context_text=chunk_gloss_compact,
                        system_glossary_context_text=chunk_gloss_compact,
                        prev_tail_text=ac.prev_tail_text,
                        raw_text=ac.raw_text,
                        is_continuation=ac.is_continuation,
                    )
                    chunk_est = _estimate_prompt_tokens(
                        chunk_msgs[0]["content"]
                        + "\n"
                        + chunk_msgs[1]["content"]
                        + "\n"
                        + ac.vi_text
                    )
                    if chunk_est > max_est_tokens:
                        reject_counts["token_limit"] += 1
                        continue
                    task_name = (
                        "translate_cont" if ac.is_continuation else "translate_chunk0"
                    )
                    target_bucket.append(
                        {
                            "id": f"{slug}:ch{ch.chapter_id:04d}:c{ac.chunk_idx}",
                            "task": task_name,
                            "book": slug,
                            "chapter_id": ch.chapter_id,
                            "chunk_idx": ac.chunk_idx,
                            "prev_tail_source_chapter_id": (
                                prev_src_cid if ac.chunk_idx == 0 else ch.chapter_id
                            ),
                            "est_total_tokens": chunk_est,
                            "messages": [
                                *chunk_msgs,
                                {"role": "assistant", "content": ac.vi_text},
                            ],
                        }
                    )
                    repair_pool.append(
                        {
                            "book": slug,
                            "chapter_id": ch.chapter_id,
                            "chunk_idx": ac.chunk_idx,
                            "is_continuation": ac.is_continuation,
                            "raw_text": ac.raw_text,
                            "vi_text": ac.vi_text,
                            "glossary_ctx": chunk_ctx_full,
                            "style_data": style_data,
                        }
                    )
                continue
            rec = {
                "id": f"{slug}:ch{ch.chapter_id:04d}:s0",
                "task": "translate_single",
                "book": slug,
                "chapter_id": ch.chapter_id,
                "chunk_idx": 0,
                "prev_tail_source_chapter_id": prev_src_cid,
                "est_total_tokens": est,
                "messages": [*msgs, {"role": "assistant", "content": vi_text}],
            }
            if slug == "gou-zai-chu-sheng-mo-men-dang-ren-cai":
                single_main.append(rec)
            else:
                single_short.append(rec)
            repair_pool.append(
                {
                    "book": slug,
                    "chapter_id": ch.chapter_id,
                    "chunk_idx": 0,
                    "is_continuation": False,
                    "raw_text": raw_text,
                    "vi_text": vi_text,
                    "glossary_ctx": ctx_full,
                    "style_data": style_data,
                }
            )

    selected_single = list(single_short)
    rem_single = max(0, single_shot_target - len(selected_single))
    selected_single.extend(_evenly_subsample(single_main, rem_single))

    kl_chunk0: list[dict[str, Any]] = []
    kl_cont: list[dict[str, Any]] = []
    kl_dir = books_dir / KIEM_LAI_SLUG
    if (kl_dir / "chapters.yaml").is_file():
        catalog, completed_ids, style_data, terms, aliases = _load_book_bundle(kl_dir)
        by_id = {ch.chapter_id: ch for ch in catalog.chapters}
        for ch in sorted(catalog.chapters, key=lambda c: c.chapter_id):
            if ch.chapter_id not in completed_ids:
                continue
            if is_holdout_chapter(KIEM_LAI_SLUG, ch.chapter_id):
                reject_counts["holdout_excluded"] += 1
                continue
            if not ch.raw_filename or not ch.translation_filename:
                continue
            raw_path = kl_dir / "raw" / ch.raw_filename
            tr_path = kl_dir / "translations" / ch.translation_filename
            if not raw_path.is_file() or not tr_path.is_file():
                continue
            raw_text = raw_path.read_text(encoding="utf-8")
            vi_text = tr_path.read_text(encoding="utf-8").strip()
            raw_chunks = split_chapter_into_semantic_chunks(
                raw_text, target_cjk=sft_chunk_target_cjk
            )
            prev_ch_tail = ""
            prev_src_cid: int | None = None
            prev_entry = by_id.get(ch.chapter_id - 1)
            if (
                prev_entry is not None
                and prev_entry.chapter_id in completed_ids
                and prev_entry.translation_filename
                and not is_holdout_chapter(KIEM_LAI_SLUG, ch.chapter_id - 1)
                and rng.random() >= empty_prev_tail_prob
            ):
                p_path = kl_dir / "translations" / prev_entry.translation_filename
                if p_path.is_file():
                    prev_ch_tail = p_path.read_text(encoding="utf-8")[-2500:]
                    prev_src_cid = ch.chapter_id - 1
            aligned = align_chunks_to_vi_paragraphs(
                chapter_id=ch.chapter_id,
                raw_chunks=raw_chunks,
                vi_full_text=vi_text,
                glossary_terms=terms,
                prev_chapter_tail=prev_ch_tail,
            )
            if not aligned:
                reject_counts["alignment_failed"] += 1
                continue
            for ac in aligned:
                ctx_full = slice_sft_glossary(
                    chapter_id=ch.chapter_id,
                    raw_text=ac.raw_text,
                    vi_text=ac.vi_text,
                    glossary_terms=terms,
                    rejected_aliases=aliases,
                )
                ok, reason = filter_aligned_chunk(ac, ctx_full)
                if not ok:
                    reject_counts[f"kl_{reason}"] += 1
                    continue
                ctx_drop, _ = apply_leaf_glossary_dropout(
                    ctx_full, ac.raw_text, dropout_rate=dropout_rate, rng=rng
                )
                gloss_compact = _format_local_glossary_compact(ctx_drop)
                msgs = build_v2112_translate_messages(
                    chapter_id=ch.chapter_id,
                    style_data=style_data,
                    glossary_context_text=gloss_compact,
                    system_glossary_context_text=gloss_compact,
                    prev_tail_text=ac.prev_tail_text,
                    raw_text=ac.raw_text,
                    is_continuation=ac.is_continuation,
                )
                est = _estimate_prompt_tokens(
                    msgs[0]["content"] + "\n" + msgs[1]["content"] + "\n" + ac.vi_text
                )
                if est > max_est_tokens:
                    reject_counts["token_limit"] += 1
                    continue
                task_name = (
                    "translate_cont" if ac.is_continuation else "translate_chunk0"
                )
                rec = {
                    "id": f"{KIEM_LAI_SLUG}:ch{ch.chapter_id:04d}:c{ac.chunk_idx}",
                    "task": task_name,
                    "book": KIEM_LAI_SLUG,
                    "chapter_id": ch.chapter_id,
                    "chunk_idx": ac.chunk_idx,
                    "prev_tail_source_chapter_id": (
                        prev_src_cid if ac.chunk_idx == 0 else ch.chapter_id
                    ),
                    "est_total_tokens": est,
                    "messages": [*msgs, {"role": "assistant", "content": ac.vi_text}],
                }
                if ac.is_continuation:
                    kl_cont.append(rec)
                else:
                    kl_chunk0.append(rec)
                repair_pool.append(
                    {
                        "book": KIEM_LAI_SLUG,
                        "chapter_id": ch.chapter_id,
                        "chunk_idx": ac.chunk_idx,
                        "is_continuation": ac.is_continuation,
                        "raw_text": ac.raw_text,
                        "vi_text": ac.vi_text,
                        "glossary_ctx": ctx_full,
                        "style_data": style_data,
                    }
                )

    c0_target = round(kiem_lai_target * 0.40)
    cont_target = kiem_lai_target - c0_target
    selected_kl = _evenly_subsample(kl_chunk0, c0_target) + _evenly_subsample(
        kl_cont, cont_target
    )

    repair_raw = synthesize_repair_samples(
        repair_pool,
        target_count=repair_target,
        rng=rng,
        max_est_tokens=max_est_tokens,
    )
    repair_records = [
        {k: v for k, v in r.items() if k not in {"broken_vi", "repair_mode"}}
        for r in repair_raw
    ]

    all_records = selected_single + selected_kl + repair_records
    assert_no_holdout_leak(all_records)
    train_rows, val_rows = split_train_val_by_chapter(
        all_records, val_target=val_target, seed=seed
    )
    assert_no_holdout_leak(train_rows)
    assert_no_holdout_leak(val_rows)

    out_dir.mkdir(parents=True, exist_ok=True)
    train_path = out_dir / "train.jsonl"
    val_path = out_dir / "val.jsonl"
    atomic_write_text(
        train_path,
        "\n".join(json.dumps(r, ensure_ascii=False) for r in train_rows)
        + ("\n" if train_rows else ""),
    )
    atomic_write_text(
        val_path,
        "\n".join(json.dumps(r, ensure_ascii=False) for r in val_rows)
        + ("\n" if val_rows else ""),
    )

    est_tokens = [int(r["est_total_tokens"]) for r in all_records]
    manifest = {
        "seed": seed,
        "dropout_rate": dropout_rate,
        "max_est_tokens": max_est_tokens,
        "sft_chunk_target_cjk": sft_chunk_target_cjk,
        "holdout_ranges": {
            k: [list(rng_t) for rng_t in v] for k, v in HOLDOUT_RANGES.items()
        },
        "excluded_books": sorted(EXCLUDED_BOOKS),
        "total_records": len(all_records),
        "train_records": len(train_rows),
        "val_records": len(val_rows),
        "by_task": dict(Counter(str(r["task"]) for r in all_records)),
        "by_book": dict(Counter(str(r["book"]) for r in all_records)),
        "est_tokens": {
            "p50": _percentile(est_tokens, 50),
            "p90": _percentile(est_tokens, 90),
            "p99": _percentile(est_tokens, 99),
            "max": max(est_tokens) if est_tokens else 0,
        },
        "rejected": dict(reject_counts),
        "sha256": {
            "train.jsonl": _sha256_file(train_path),
            "val.jsonl": _sha256_file(val_path),
        },
    }
    atomic_write_text(
        out_dir / "manifest.json",
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
    )
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.phase3_sft.build_dataset",
        description="Build Step 3.1 Tien Hiep SFT dataset matching v2.11.2 prompts.",
    )
    parser.add_argument("--books-dir", type=Path, default=REPO_ROOT / "books")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--single-shot-target", type=int, default=1200)
    parser.add_argument("--kiem-lai-target", type=int, default=1200)
    parser.add_argument("--repair-target", type=int, default=120)
    parser.add_argument("--val-target", type=int, default=100)
    parser.add_argument("--dropout-rate", type=float, default=0.15)
    parser.add_argument("--sft-chunk-target-cjk", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=PHASE3_SEED)
    args = parser.parse_args(argv)
    manifest = build_phase3_dataset(
        books_dir=args.books_dir,
        out_dir=args.out_dir,
        single_shot_target=args.single_shot_target,
        kiem_lai_target=args.kiem_lai_target,
        repair_target=args.repair_target,
        val_target=args.val_target,
        dropout_rate=args.dropout_rate,
        sft_chunk_target_cjk=args.sft_chunk_target_cjk,
        seed=args.seed,
    )
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
