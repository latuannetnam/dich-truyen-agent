from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from dich_truyen_agent.storage import sha256_file
from tools.hybrid_benchmark.v2120.calibrate import calibrate
from tools.hybrid_benchmark.v2120.manifest import (
    GOU_ZAI,
    KHAI_CUC,
    KIEM_LAI,
    MO_RI,
    SHU_SHI,
)


def _seed_anchor(base: Path, slug: str, cids: list[int], line: str) -> None:
    bdir = base / slug
    (bdir / "raw").mkdir(parents=True, exist_ok=True)
    cat = []
    st = []
    for cid in cids:
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        rf.write_text(f"第{cid}章\n" + (line * 4), encoding="utf-8")
        cat.append(
            {
                "chapter_id": cid,
                "original_title": f"C{cid}",
                "raw_filename": rf.name,
                "translation_filename": rf.name,
            }
        )
        st.append(
            {
                "chapter_id": cid,
                "raw": {"status": "completed", "sha256": sha256_file(rf)},
                "translation": {"status": "pending"},
            }
        )
    (bdir / "book.yaml").write_text(f"book_slug: {slug}\n", encoding="utf-8")
    (bdir / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": cat}), encoding="utf-8"
    )
    (bdir / "state.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": st}), encoding="utf-8"
    )


@pytest.fixture
def calibration_case(tmp_path: Path):
    def _run(*, order: str = "normal"):
        books = tmp_path / f"books-{order}"
        root = tmp_path / f"out-{order}"
        easy_line = "林青走进山门。他抬头看天，笑着说：“今天天气不错。”\n"
        hard_line = (
            "然则夫君子之学，是以吾辈未尝轻言之乎者也；"
            "盖闻陈平安携欧阳青于青云宗问剑，长老道友诸位皆叹其蔚为大观、不可胜数。\n"
        )
        ids = list(range(120, 200))
        _seed_anchor(books, GOU_ZAI, ids, easy_line)
        _seed_anchor(books, KIEM_LAI, ids, hard_line)
        for cross in (KHAI_CUC, MO_RI, SHU_SHI):
            _seed_anchor(books, cross, [1, 2, 3], easy_line)
        return calibrate(
            books,
            root,
            book_order=(KIEM_LAI, GOU_ZAI)
            if order == "reverse"
            else (GOU_ZAI, KIEM_LAI),
        )

    return _run


def test_calibration_is_stable(calibration_case):
    a = calibration_case(order="normal")
    b = calibration_case(order="reverse")
    assert a["digest"] == b["digest"] and len(a["folds"]) == 4
    assert a["cross_reads"] == 0


def test_load_calibration_verifies_digest_fingerprint_and_resume_env(
    tmp_path: Path, calibration_case, monkeypatch: pytest.MonkeyPatch
):
    from dich_truyen_agent.orchestrator.calibration import (
        DEFAULT_MODEL_FINGERPRINT,
        load_calibration,
        resolve_calibration_from_env,
    )

    art = calibration_case(order="normal")
    cal_file = tmp_path / "out-normal" / "calibration.json"
    loaded = load_calibration(
        cal_file,
        art["digest"],
        expected_fingerprint=DEFAULT_MODEL_FINGERPRINT,
    )
    assert loaded["digest"] == art["digest"]

    # Wrong digest rejected
    with pytest.raises(ValueError, match="digest mismatch"):
        load_calibration(cal_file, "0" * 64)

    # Wrong model fingerprint rejected
    with pytest.raises(ValueError, match="model_fingerprint"):
        load_calibration(
            cal_file,
            art["digest"],
            expected_fingerprint={**DEFAULT_MODEL_FINGERPRINT, "quant": "fp16"},
        )

    # New run reads env; resume ignores env and uses pinned policy only
    monkeypatch.setenv("DICH_TRUYEN_DIFFICULTY_CALIBRATION", str(cal_file))
    monkeypatch.setenv("DICH_TRUYEN_DIFFICULTY_DIGEST", art["digest"])
    assert resolve_calibration_from_env(resume=False) == (str(cal_file), art["digest"])
    assert resolve_calibration_from_env(resume=True, saved_policy={}) == (None, None)

    # Cross book cannot be used for calibration
    books = tmp_path / "books-normal"
    with pytest.raises(PermissionError, match="cross book"):
        calibrate(books, tmp_path / "bad-out", easy_book=KHAI_CUC, hard_book=KIEM_LAI)
