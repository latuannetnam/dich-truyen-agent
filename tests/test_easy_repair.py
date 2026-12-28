from __future__ import annotations

from hashlib import sha256

from dich_truyen_agent.orchestrator.easy_repair import (
    accept_revision,
    repair_candidate,
)


def _cand(text: str) -> dict:
    return {
        "chapter_id": 4,
        "text": text,
        "candidate_hash": sha256(text.encode("utf-8")).hexdigest(),
        "lineage": [],
    }


def test_new_failure_vetoes_patch():
    assert not accept_revision({"a", "b"}, {"c"}, {"a", "b"}, True)
    assert accept_revision({"a", "b"}, {"b"}, {"a"}, True)
    assert not accept_revision({"a"}, set(), {"a"}, False)


def test_local_skips_critical_and_correct_repair_avoids_rescue():
    local_calls = 0
    rescue_calls = 0

    def local_patch(text: str, defect: dict, allowed: list[int]):
        nonlocal local_calls
        local_calls += 1
        if defect["code"] == "num":
            return {1: "Số 100"}
        return {2: "Câu sạch"}

    def audit(text: str, _cand_obj: dict) -> set[str]:
        out: set[str] = set()
        if "Số 10\n" in text or text.startswith("Số 10\n"):
            out.add("num:s1")
        if "Lỗi\n" in text or text.endswith("Lỗi"):
            out.add("alias:s2")
        return out

    def rescue(_text: str, _ids: list[str]):
        nonlocal rescue_calls
        rescue_calls += 1
        return {"status": "ok", "text": "rescued"}

    cand = _cand("Số 10\nLỗi")
    findings = [
        {
            "code": "num",
            "severity": "error",
            "source_ids": ["s1"],
            "allowed_lines": [1],
            "confirmed": True,
        },
        {
            "code": "alias",
            "severity": "error",
            "source_ids": ["s2"],
            "allowed_lines": [2],
            "confirmed": True,
        },
    ]
    res = repair_candidate(
        cand,
        findings,
        {"audit": audit, "local_patch": local_patch, "agy_rescue": rescue},
    )
    assert res["status"] == "ok"
    assert res["text"] == "Số 100\nCâu sạch"
    assert local_calls == 2
    assert rescue_calls == 0

    # Critical defect skips local patch entirely and requires independent verify
    crit_local = 0
    verified = 0

    def crit_local_fn(_t, _d, _a):
        nonlocal crit_local
        crit_local += 1
        return {1: "wrong"}

    def crit_agy(_t, _defs, _ids):
        return {"status": "ok", "text": "Không đồng ý.", "intact": True}

    def crit_verify(_t, _ids):
        nonlocal verified
        verified += 1
        return {"ok": True}

    c_res = repair_candidate(
        _cand("Đã đồng ý."),
        [
            {
                "code": "negation_flip",
                "severity": "critical",
                "source_ids": ["s1"],
                "allowed_lines": [1],
                "confirmed": True,
            }
        ],
        {
            "audit": lambda t, _: set() if "Không" in t else {"negation_flip:s1"},
            "local_patch": crit_local_fn,
            "agy_patch": crit_agy,
            "verify": crit_verify,
        },
    )
    assert c_res["status"] == "ok"
    assert crit_local == 0
    assert verified == 1


def test_combined_regression_rejected_and_counters_do_not_reset():
    # Two patches succeed individually, but combining them introduces an adjacent negation flip.
    def local_patch(_t: str, defect: dict, _a: list[int]):
        return {defect["allowed_lines"][0]: f"fixed-{defect['code']}"}

    def audit(text: str, _c: dict) -> set[str]:
        if "fixed-a" in text and "fixed-b" in text:
            return {"negation_flip:s3"}  # combination breaks neighbor!
        out: set[str] = set()
        if "bad-a" in text:
            out.add("a:s1")
        if "bad-b" in text:
            out.add("b:s2")
        return out

    ctx = {"audit": audit, "local_patch": local_patch}
    cand = _cand("bad-a\nbad-b")
    findings = [
        {
            "code": "a",
            "severity": "error",
            "source_ids": ["s1"],
            "allowed_lines": [1],
            "confirmed": True,
        },
        {
            "code": "b",
            "severity": "error",
            "source_ids": ["s2"],
            "allowed_lines": [2],
            "confirmed": True,
        },
    ]
    r1 = repair_candidate(cand, findings, ctx)
    assert r1["status"] == "blocked"
    assert r1["error_code"] == "needs_repair"
    assert r1["text"] == "bad-a\nbad-b"  # reverted to safe base

    # Re-calling with same ctx counters does NOT re-invoke local patch
    calls = 0

    def spy_local(*_args):
        nonlocal calls
        calls += 1
        return {1: "fixed-a"}

    ctx["local_patch"] = spy_local
    r2 = repair_candidate(cand, findings, ctx)
    assert r2["status"] == "blocked"
    assert calls == 0


def test_python_normalize_converts_cjk_brackets_and_is_idempotent():
    from dich_truyen_agent.orchestrator.easy_repair import _python_normalize

    raw_out = "# Chương 4: Sơn Môn  \n\n【Linh thạch 100】，“Xin chào”！  "
    once = _python_normalize(raw_out)
    twice = _python_normalize(once)
    assert "【" not in once and "】" not in once
    assert "[Linh thạch 100]" in once
    assert "“Xin chào”!" in once
    assert once == twice
    assert all(not ln.endswith((" ", "\t")) for ln in once.splitlines())
