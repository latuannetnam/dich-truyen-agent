"""Tests for pilot screening, exact Decimal equivalence boundaries, and Gate 1-4 decisions."""

from tools.hybrid_benchmark.hy30.decision import (
    evaluate_gate1_pilot,
    evaluate_gate2_local,
    evaluate_gate3_hybrid,
    evaluate_gate4_continuous,
    historical_reference,
    pilot,
    verdict,
)


def test_boundaries():
    assert pilot(-0.30, False, False) == "pass"
    assert pilot(-0.70, False, False) == "dev_once"
    assert pilot(-0.71, False, False) == "stop"
    assert pilot(-0.50, False, True) == "stop"
    assert pilot(-0.10, True, False) == "stop"
    assert verdict((-0.20, 0.20), (-0.15, 0.15)) == "equivalent"
    assert verdict((-0.21, 0.1), (0, 0.1)) == "uncertain"
    assert verdict((0.01, 0.3), (0, 0.1)) == "noninferior"


def test_gate1_pilot_completeness_and_single_retry():
    inc = evaluate_gate1_pilot(
        local_outputs_g=16,
        local_outputs_t=17,
        graded_pairs=5,
        delta_l=-0.1,
        errors_t=0,
        errors_g=0,
        repeated_omission_or_role_chapters=0,
        used_retry=False,
    )
    assert inc["status"] == "incomplete"

    retry = evaluate_gate1_pilot(
        local_outputs_g=17,
        local_outputs_t=17,
        graded_pairs=5,
        delta_l=-0.5,
        errors_t=0,
        errors_g=0,
        repeated_omission_or_role_chapters=0,
        used_retry=False,
        hypothesis="adjust delimiter",
    )
    assert (
        retry["decision"] == "dev_once"
        and retry["requires_new_manifest_and_pilot"] is True
    )


def test_gate2_and_gate3_exact_decimal_and_unlock_guards():
    s_ok = {
        "status": "ok",
        "L": {
            "mean_delta": -0.20,
            "axis_deltas": [-0.20, -0.30, 0.0, 0.0, 0.0],
            "errors_t": 1,
            "errors_g": 1,
            "leave_one_book_out": {"b1": -0.1, "b2": -0.1},
        },
        "H": {
            "mean_delta": -0.15,
            "axis_deltas": [-0.20, -0.30, 0.0, 0.0, 0.0],
            "errors_t": 0,
            "errors_g": 1,
            "leave_one_book_out": {"b1": -0.05, "b2": -0.05},
        },
        "ci_L": (-0.20, 0.20),
        "ci_H": (0.01, 0.14),
    }
    g2 = evaluate_gate2_local(s_ok, eligible=45, paired=45)
    assert g2["status"] == "pass" and g2["interval"] == "pending"

    g3 = evaluate_gate3_hybrid(
        s_ok, operational_result={"passed": True, "status": "pass"}
    )
    assert g3["status"] == "pass" and g3["unlocks_continuous"] is True
    assert g3["verdict"] == "equivalent"
    assert g3["superior_stages"] == ["H"]

    # Bracket failure on T H blocks even if CI passes.
    g3_bk = evaluate_gate3_hybrid(
        s_ok,
        operational_result={"passed": True, "status": "pass"},
        t_h_bracket_failures=1,
    )
    assert g3_bk["status"] == "fail" and g3_bk["unlocks_continuous"] is False

    # Uncertain CI never unlocks continuous 40.
    s_unc = {**s_ok, "ci_L": (-0.21, 0.10)}
    g3_unc = evaluate_gate3_hybrid(
        s_unc, operational_result={"passed": True, "status": "pass"}
    )
    assert g3_unc["verdict"] == "uncertain" and g3_unc["unlocks_continuous"] is False

    # Leave-one-book-out flip blocks 40.
    s_flip = {**s_ok, "L": {**s_ok["L"], "leave_one_book_out": {"b1": -0.25}}}
    g3_flip = evaluate_gate3_hybrid(
        s_flip, operational_result={"passed": True, "status": "pass"}
    )
    assert g3_flip["unlocks_continuous"] is False
    assert "leave_one_book_out_flip" in g3_flip["reasons"]

    # Historical reference stays separate from verdict.
    ref = historical_reference(
        local_score=7.5, hybrid_score=8.0, agy_score=9.0, errors_h=0, errors_a=0
    )
    assert ref["reference_only"] is True and all(v is True for v in ref.values())


def test_gate4_continuous_never_pools_45():
    res = evaluate_gate4_continuous(
        count=40,
        delta_l=-0.10,
        delta_h=-0.05,
        errors_l_t=0,
        errors_l_g=0,
        errors_h_t=0,
        errors_h_g=0,
        operational_result={"passed": True, "status": "pass"},
        route_switched_to_agy=True,
    )
    assert res["status"] == "fail" and res["pooled_with_45"] is False
    assert "route_switched_to_agy" in res["reasons"]


def test_exact_decimal_boundary_and_missing_axis_deltas():
    # I11: 7.8 - 8.0 and 7.85 - 8.0 must NOT fail due to IEEE 754 float noise.
    from tools.hybrid_benchmark.hy30.paired import (
        build_paired_table,
        summarize_main_pairs,
    )
    from tools.hybrid_benchmark.hy30.suite import BLOCKS

    main_blocks = tuple(b for b in BLOCKS if b.phase == "main")
    digests = {}
    ratings = []
    for bi, blk in enumerate(main_blocks):
        for cid in blk.ids:
            sh = f"{bi:02d}{cid:04d}".ljust(64, "0")
            digests[(blk.book, cid)] = sh
            for stage, t_score in (("L", 7.8), ("H", 7.85)):
                for branch, score in (("G", 8.0), ("T", t_score)):
                    ratings.append(
                        {
                            "machine": "windows",
                            "freeze": "fp",
                            "block": blk.key,
                            "book": blk.book,
                            "chapter": cid,
                            "stage": stage,
                            "branch": branch,
                            "label": "prose",
                            "status": "scored",
                            "score": score,
                            "vector": [score] * 5,
                            "errors": 0,
                            "raw_cjk": 1000,
                            "source_hash": sh,
                        }
                    )
    table = build_paired_table(
        ratings, main_blocks, digests, machine="windows", freeze="fp"
    )
    summary = summarize_main_pairs(table)
    g2 = evaluate_gate2_local(summary, eligible=45, paired=45)
    assert g2["status"] == "pass"
    g3 = evaluate_gate3_hybrid(
        summary, operational_result={"passed": True, "status": "pass"}
    )
    assert g3["status"] == "pass" and g3["verdict"] == "equivalent"

    # I10: missing axis_deltas must fail closed instead of skipping meaning/fluency checks.
    bad_summary = {
        **summary,
        "L": {**summary["L"], "axis_deltas": None},
    }
    assert evaluate_gate2_local(bad_summary, eligible=45, paired=45)["status"] == "fail"
