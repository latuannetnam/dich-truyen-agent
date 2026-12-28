from __future__ import annotations

import pytest

from dich_truyen_agent.orchestrator.difficulty import (
    classify,
    fit_anchors,
    leave_one_quartile_out,
    route_score,
)
from dich_truyen_agent.orchestrator.difficulty_features import (
    FEATURE_VERSION,
    GROUP_SIGNALS,
)


def _make_windows(
    base_val: float, count: int = 8, *, prose_per_win: int = 5
) -> list[dict]:
    wins: list[dict] = []
    for i in range(count):
        feats = {
            sig: base_val + (i * 0.1) for sigs in GROUP_SIGNALS.values() for sig in sigs
        }
        wins.append(
            {
                "first": i * prose_per_win + 1,
                "last": (i + 1) * prose_per_win,
                "prose_count": prose_per_win,
                "features": feats,
                "missing": [],
                "feature_version": FEATURE_VERSION,
            }
        )
    return wins


def test_ambiguity_guards():
    assert route_score(30, 30, 30, 20, 0.70, True) == "easy"
    assert route_score(70, 70, 70, 20, 1, True) == "hard"
    assert route_score(10, 20, 70, 20, 1, True) == "uncertain"
    assert route_score(10, 20, 30, 19, 1, True) == "uncertain"
    assert route_score(10, 10, 10, 20, 0.6999, True) == "uncertain"
    assert route_score(10, 10, 10, 20, 1.0, False) == "uncertain"
    assert route_score(30.0001, 30.0, 30.0, 20, 1.0, True) == "uncertain"


def test_fit_anchors_drops_equal_and_classifies_invariantly():
    easy = _make_windows(1.0)
    hard = _make_windows(10.0)
    # Force one signal equal across both anchors -> must be dropped
    for w in easy:
        w["features"]["special_structure_per_1k"] = 5.0
    for w in hard:
        w["features"]["special_structure_per_1k"] = 5.0

    anchors = fit_anchors(easy, hard)
    assert anchors["dropped_signals"]["special_structure_per_1k"] == "equal_anchors"
    assert "special_structure" in anchors["dropped_groups"]

    r_easy = classify(easy, anchors)
    r_hard = classify(hard, anchors)
    assert r_easy["label"] == "easy"
    assert r_hard["label"] == "hard"
    assert len(r_easy["quartiles"]) == 4

    # Slug/title metadata does not influence score
    renamed = [{**w, "book_slug": "completely-different-book"} for w in easy]
    assert classify(renamed, anchors)["score"] == r_easy["score"]

    # Leave-one-quartile-out separates all 4 folds
    folds = leave_one_quartile_out(easy, hard)
    assert len(folds) == 4
    assert all(f["status"] == "ok" and f["separated"] for f in folds)


def test_missing_core_and_stale_digest_and_short_book():
    easy = _make_windows(1.0)
    hard = _make_windows(10.0)
    anchors = fit_anchors(easy, hard)

    # Remove both core groups -> must return uncertain
    no_core = _make_windows(1.0, count=4, prose_per_win=6)
    for w in no_core:
        for sig in GROUP_SIGNALS["classical"] + GROUP_SIGNALS["sentence_structure"]:
            w["features"][sig] = None
    res_no_core = classify(no_core, anchors)
    assert res_no_core["label"] == "uncertain"
    assert "missing_core_signals" in res_no_core["reasons"]

    # Few chapters (<20 prose) -> uncertain
    short = _make_windows(1.0, count=2, prose_per_win=5)
    assert classify(short, anchors)["label"] == "uncertain"

    # Peak >= 70 on otherwise easy book -> uncertain
    spiky = _make_windows(1.0, count=5, prose_per_win=5)
    for sigs in GROUP_SIGNALS.values():
        for sig in sigs:
            spiky[2]["features"][sig] = 10.0
    res_spiky = classify(spiky, anchors)
    assert res_spiky["label"] == "uncertain"
    assert "high_window_peak" in res_spiky["reasons"]

    # Stale digest raises ValueError (technical exception, never locks agy)
    bad = {**anchors, "digest": "0" * 64}
    with pytest.raises(ValueError, match="digest"):
        classify(easy, bad)
