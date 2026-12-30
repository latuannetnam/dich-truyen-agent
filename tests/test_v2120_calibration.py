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


def test_shipped_canonical_calibration_artifact_loads():
    from dich_truyen_agent.orchestrator.calibration import (
        DEFAULT_MODEL_FINGERPRINT,
        load_calibration,
    )
    from dich_truyen_agent.paths import PROJECT_ROOT

    cal_path = PROJECT_ROOT / "templates" / "calibration" / "v2120-gemma4-26b-qat.json"
    expected_digest = "e108299c46236ff848ced61e8dcc1674bf7f962105fce6fa96be97274feecf0d"
    loaded = load_calibration(
        cal_path,
        expected_digest,
        expected_fingerprint=DEFAULT_MODEL_FINGERPRINT,
    )
    assert loaded["digest"] == expected_digest
    assert loaded["separates_anchors"] is True


def test_resolve_calibration_from_env_file_and_relative_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from dich_truyen_agent.orchestrator.calibration import (
        resolve_calibration_from_env,
        resolve_calibration_path,
    )

    monkeypatch.delenv("DICH_TRUYEN_DIFFICULTY_CALIBRATION", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_DIFFICULTY_DIGEST", raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_DIFFICULTY_CALIBRATION=templates/calibration/v2120-gemma4-26b-qat.json\n"
        "DICH_TRUYEN_DIFFICULTY_DIGEST=e108299c46236ff848ced61e8dcc1674bf7f962105fce6fa96be97274feecf0d\n",
        encoding="utf-8",
    )

    # Reads from env_file on new runs when OS env is unset
    assert resolve_calibration_from_env(resume=False, env_file=env_file) == (
        "templates/calibration/v2120-gemma4-26b-qat.json",
        "e108299c46236ff848ced61e8dcc1674bf7f962105fce6fa96be97274feecf0d",
    )
    # OS env takes precedence over env_file
    monkeypatch.setenv("DICH_TRUYEN_DIFFICULTY_CALIBRATION", "override.json")
    assert resolve_calibration_from_env(resume=False, env_file=env_file)[0] == (
        "override.json"
    )
    # Resume ignores both OS env and env_file, using pinned saved_policy only
    assert resolve_calibration_from_env(
        resume=True, saved_policy={}, env_file=env_file
    ) == (None, None)
    assert resolve_calibration_from_env(
        resume=True,
        saved_policy={
            "difficulty_calibration_path": "pinned.json",
            "difficulty_calibration_digest": "abc",
        },
        env_file=env_file,
    ) == ("pinned.json", "abc")

    # Relative path resolution against project_root
    rel = resolve_calibration_path(
        "templates/calibration/v2120-gemma4-26b-qat.json", project_root=tmp_path
    )
    assert rel == tmp_path / "templates" / "calibration" / "v2120-gemma4-26b-qat.json"
    abs_p = (tmp_path / "custom.json").resolve()
    assert resolve_calibration_path(abs_p, project_root=tmp_path / "other") == abs_p


def test_resolve_auto_calibration_uses_bundled_default_and_pauses_on_broken_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from dich_truyen_agent.orchestrator.calibration import (
        BUNDLED_DEFAULT_CALIBRATION_DIGEST,
        BUNDLED_DEFAULT_CALIBRATION_RELPATH,
        resolve_auto_calibration,
    )

    monkeypatch.delenv("DICH_TRUYEN_DIFFICULTY_CALIBRATION", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_DIFFICULTY_DIGEST", raising=False)

    project_root = Path(__file__).resolve().parents[1]
    assert (project_root / BUNDLED_DEFAULT_CALIBRATION_RELPATH).is_file()
    assert len(BUNDLED_DEFAULT_CALIBRATION_DIGEST) == 64

    empty_cfg = SimpleNamespace(
        difficulty_calibration_path=None,
        difficulty_calibration_digest=None,
    )
    ok = resolve_auto_calibration(
        empty_cfg,
        project_root=project_root,
        resume=False,
        env_file=tmp_path / "missing.env",
    )
    assert ok["ok"] is True
    assert ok["anchors"]["feature_version"] == "v2130-features-v1"
    assert "ood_thresholds" in ok["anchors"]

    # Partial env override must pause with remediation, never silently fall back
    monkeypatch.setenv(
        "DICH_TRUYEN_DIFFICULTY_CALIBRATION",
        "templates/calibration/v2130-gemma4-26b-qat.json",
    )
    partial = resolve_auto_calibration(
        empty_cfg,
        project_root=project_root,
        resume=False,
        env_file=tmp_path / "missing.env",
    )
    assert partial["ok"] is False
    assert partial["status"] == "paused"
    assert partial["error_code"] == "calibration_remediation_required"
    assert "[Nguyên nhân]" in partial["error_message"]
    assert "[Cách khắc phục]" in partial["error_message"]
    assert "[Lệnh chạy tiếp]" in partial["error_message"]

    # Wrong digest must pause with remediation
    monkeypatch.setenv("DICH_TRUYEN_DIFFICULTY_DIGEST", "0" * 64)
    bad_dig = resolve_auto_calibration(
        empty_cfg,
        project_root=project_root,
        resume=False,
        env_file=tmp_path / "missing.env",
    )
    assert bad_dig["ok"] is False
    assert bad_dig["status"] == "paused"
    assert bad_dig["error_code"] == "calibration_remediation_required"
