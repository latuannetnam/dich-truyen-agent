from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from tools.phase3_sft.build_dataset import _evenly_subsample, build_phase3_dataset


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_fake_book(
    books_dir: Path,
    slug: str,
    chapter_ids: list[int],
    *,
    cjk_len: int = 1200,
    pending_ids: set[int] | None = None,
    bad_header_ids: set[int] | None = None,
    alias_leak_ids: set[int] | None = None,
    with_conflict_report: bool = True,
) -> None:
    b = books_dir / slug
    (b / "raw").mkdir(parents=True)
    (b / "translations").mkdir(parents=True)
    pending = pending_ids or set()
    bad_headers = bad_header_ids or set()
    alias_leaks = alias_leak_ids or set()

    chapters = []
    state_chapters = []
    for cid in chapter_ids:
        raw_fn = f"{cid:04d}-ch.txt"
        tr_fn = f"{cid:04d}-ch.txt"
        raw_body = "\n\n".join(
            [
                f"第{cid}章 测试",
                "陈平安挥出剑气。" + ("星" * (cjk_len // 3)),
                "“他笑了。”" + ("月" * (cjk_len // 3)),
                "风过长街，灯火渐暗。" + ("云" * (cjk_len // 3)),
            ]
        )
        header = (
            f"# Chương {cid + 500}: Sai Tiêu Đề"
            if cid in bad_headers
            else f"# Chương {cid}: Thử Nghiệm"
        )
        second_line = (
            "“Hắn cười khẽ, Trần Bình cũ bỗng ngẩn người.” "
            + ("Ánh trăng sáng rọi. " * 95)
            if cid in alias_leaks
            else "“Hắn cười khẽ.” " + ("Ánh trăng sáng rọi. " * 95)
        )
        tr_body = "\n\n".join(
            [
                header,
                "Trần Bình An vung ra kiếm khí. " + ("Lời văn mượt mà. " * 95),
                second_line,
                "Gió lùa qua phố dài, đèn lồng dần tắt. " + ("Mây trôi lững lờ. " * 95),
            ]
        )
        (b / "raw" / raw_fn).write_text(raw_body, encoding="utf-8")
        (b / "translations" / tr_fn).write_text(tr_body, encoding="utf-8")
        chapters.append(
            {
                "chapter_id": cid,
                "slug": f"ch-{cid}",
                "source_url": f"https://example.test/{slug}/{cid}",
                "original_title": f"第{cid}章 测试",
                "raw_filename": raw_fn,
                "translation_filename": tr_fn,
            }
        )
        if cid in pending:
            tr_stage = {"status": "pending"}
        else:
            tr_stage = {
                "status": "completed",
                "canonical_path": f"translations/{tr_fn}",
                "sha256": _sha256_text(tr_body),
            }
        state_chapters.append(
            {
                "chapter_id": cid,
                "raw": {
                    "status": "completed",
                    "canonical_path": f"raw/{raw_fn}",
                    "sha256": _sha256_text(raw_body),
                },
                "translation": tr_stage,
            }
        )

    (b / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": chapters}, allow_unicode=True),
        encoding="utf-8",
    )
    (b / "state.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "chapters": state_chapters}, allow_unicode=True
        ),
        encoding="utf-8",
    )
    (b / "style.yaml").write_text(
        yaml.safe_dump(
            {"name": "tien_hiep", "tone": "cổ phong", "guidelines": ["Giữ Hán-Việt"]},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (b / "glossary.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "terms": {
                    "陈平安": {
                        "translation": "Trần Bình An",
                        "category": "character",
                        "narrator_pronoun": "hắn",
                        "source": "manual",
                    },
                    "剑气": {
                        "translation": "kiếm khí",
                        "category": "term",
                        "source": "manual",
                    },
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    if with_conflict_report:
        (b / "reports").mkdir(parents=True)
        (b / "reports" / "glossary-conflicts.yaml").write_text(
            yaml.safe_dump(
                {
                    "schema_version": 1,
                    "conflicts": [
                        {
                            "term": "陈平安",
                            "existing_translation": "Trần Bình An",
                            "existing_source": "manual",
                            "proposed_translation": "Trần Bình cũ",
                            "proposed_source": "chapter_1_proposal",
                            "chapter_id": 1,
                        }
                    ],
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )


def test_build_phase3_dataset_excludes_holdout_and_writes_manifest(
    tmp_path: Path,
) -> None:
    books_dir = tmp_path / "books"
    out_dir = tmp_path / "out"
    # Include both holdout (84, 85, 1495) and clean chapters
    _write_fake_book(books_dir, "kiem-lai", [84, 85, 96, 97, 98, 99], cjk_len=1200)
    _write_fake_book(
        books_dir,
        "gou-zai-chu-sheng-mo-men-dang-ren-cai",
        [10, 11, 12, 13, 1495],
        cjk_len=1200,
    )
    manifest = build_phase3_dataset(
        books_dir=books_dir,
        out_dir=out_dir,
        single_shot_target=4,
        kiem_lai_target=4,
        repair_target=2,
        val_target=2,
        seed=20261225,
    )
    train_rows = [
        json.loads(line)
        for line in (out_dir / "train.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    val_rows = [
        json.loads(line)
        for line in (out_dir / "val.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    all_rows = train_rows + val_rows
    assert manifest["total_records"] == len(all_rows)
    assert manifest["sha256"]["train.jsonl"]
    assert manifest["sha256"]["val.jsonl"]
    assert all(r["chapter_id"] not in {84, 85, 1495} for r in all_rows)
    assert all(r["est_total_tokens"] <= 7900 for r in all_rows)
    assert any(r["task"] == "repair_json" for r in all_rows)
    assert all(len(r["messages"]) == 3 for r in all_rows)
    assert all("broken_vi" not in r and "repair_mode" not in r for r in all_rows)
    # Chapter 96 follows holdout chapter 95, so prev_tail must be empty.
    ch96 = [r for r in all_rows if r["book"] == "kiem-lai" and r["chapter_id"] == 96]
    assert ch96
    assert all(r["prev_tail_source_chapter_id"] is None for r in ch96)


def test_build_phase3_dataset_rejects_bad_header_alias_and_pending_state(
    tmp_path: Path,
) -> None:
    books_dir = tmp_path / "books"
    out_dir = tmp_path / "out"
    _write_fake_book(
        books_dir,
        "gou-zai-chu-sheng-mo-men-dang-ren-cai",
        [20, 21, 22, 23],
        cjk_len=1200,
        pending_ids={21},
        bad_header_ids={22},
        alias_leak_ids={23},
        with_conflict_report=True,
    )
    manifest = build_phase3_dataset(
        books_dir=books_dir,
        out_dir=out_dir,
        single_shot_target=10,
        kiem_lai_target=0,
        repair_target=0,
        val_target=0,
        seed=20261225,
    )
    train_rows = [
        json.loads(line)
        for line in (out_dir / "train.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [r["chapter_id"] for r in train_rows] == [20]
    assert manifest["rejected"]["single_quality_gate"] == 2
    assert manifest["train_records"] == 1
    assert manifest["val_records"] == 0


def test_evenly_subsample_zero_limit_returns_empty() -> None:
    items = [{"id": i} for i in range(5)]
    assert _evenly_subsample(items, 0) == []
    assert _evenly_subsample(items, -1) == []
    assert _evenly_subsample(items, 1) == [{"id": 0}]
    assert _evenly_subsample(items, 3) == [{"id": 0}, {"id": 2}, {"id": 4}]
