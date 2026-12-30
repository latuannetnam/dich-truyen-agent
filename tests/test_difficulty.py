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


def test_ood_thresholds_fit_from_anchors_and_route_easy_foreign_to_uncertain():
    from dich_truyen_agent.orchestrator.difficulty import (
        SUPPORTED_FEATURE_VERSIONS,
        classify,
        fit_anchors,
    )

    assert "v2120-features-v2" in SUPPORTED_FEATURE_VERSIONS
    assert "v2130-features-v1" in SUPPORTED_FEATURE_VERSIONS

    def _win(first: int, classical: float, p90: float, dots: float, foreign: float):
        return {
            "first": first,
            "last": first + 19,
            "chapter_count": 20,
            "prose_count": 20,
            "note_count": 0,
            "feature_version": "v2130-features-v1",
            "features": {
                "classical_cues_per_1k": classical,
                "p90_cjk_per_sentence": p90,
                "avg_clauses_per_sentence": 2.5 if classical < 7 else 4.0,
                "distinct_entities_per_1k": 6.0 if classical < 7 else 8.0,
                "median_cjk_per_chapter": 2000.0 if classical < 7 else 8500.0,
                "iqr_over_median": 0.1 if classical < 7 else 0.4,
                "omitted_subject_rate": 0.45 if classical < 7 else 0.55,
                "transliteration_dots_per_1k": dots,
                "foreign_entities_per_1k": foreign,
            },
        }

    easy_wins = [_win(i * 20 + 1, 5.0, 38.0, 0.02, 1.5) for i in range(4)]
    hard_wins = [_win(i * 20 + 1, 9.0, 68.0, 0.0, 0.9) for i in range(4)]
    anchors = fit_anchors(easy_wins, hard_wins)
    assert anchors["ood_thresholds"] == {
        "transliteration_dots_median": 0.35,
        "transliteration_dots_p90": 0.5,
        "foreign_entities_median": 4.5,
    }

    # Normal easy Chinese novel stays easy
    cn_easy = classify([_win(1, 5.2, 39.0, 0.01, 1.2)], anchors)
    assert cn_easy["label"] == "easy"
    assert cn_easy["ood"]["triggered"] is False

    # Western fantasy easy-score novel triggers OOD -> uncertain
    wf_dots = classify([_win(1, 4.8, 37.0, 0.55, 2.0)], anchors)
    assert wf_dots["label"] == "uncertain"
    assert wf_dots["ood"]["triggered"] is True
    assert "transliteration_dots" in wf_dots["ood"]["reasons"]
    assert "ood_transliteration" in wf_dots["reasons"]

    # High foreign entity density triggers OOD -> uncertain
    wf_ent = classify([_win(1, 4.8, 37.0, 0.0, 6.2)], anchors)
    assert wf_ent["label"] == "uncertain"
    assert wf_ent["ood"]["triggered"] is True
    assert "foreign_entities" in wf_ent["ood"]["reasons"]

    # Hard novel stays hard even with high transliteration dots
    wf_hard = classify([_win(1, 9.5, 70.0, 0.9, 8.0)], anchors)
    assert wf_hard["label"] == "hard"
