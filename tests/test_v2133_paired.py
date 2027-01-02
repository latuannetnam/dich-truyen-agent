from decimal import Decimal
import pytest

from tools.hybrid_benchmark.v2133.paired import (
    build_review_queue,
    interval,
    pair_records,
    summarize_paired,
)


def test_blocks_are_the_sampling_unit():
    blocks = {b: [[0, 0, 0] for _ in range(5)] for b in ("a", "b")}
    assert interval(blocks) == (Decimal(0), Decimal(0))
    with pytest.raises(ValueError):
        interval({"a": blocks["a"]})


def test_interval_boundaries_and_rejections():
    fixed = {b: [["-0.10", "-0.10", "-0.10"] for _ in range(5)] for b in ("a", "b")}
    assert interval(fixed) == (Decimal("-0.10"), Decimal("-0.10"))

    # Fewer than 4 blocks in one book rejected
    with pytest.raises(ValueError):
        interval({"a": [[0, 0, 0]] * 3, "b": [[0, 0, 0]] * 7})

    # Fewer than 10 total blocks rejected
    with pytest.raises(ValueError):
        interval({"a": [[0, 0, 0]] * 4, "b": [[0, 0, 0]] * 4})

    # Incomplete block (len != 3) rejected
    with pytest.raises(ValueError):
        interval({"a": [[0, 0]] * 5, "b": [[0, 0, 0]] * 5})

    # NaN / Infinity / bool rejected
    bad = {b: [[0, 0, 0] for _ in range(5)] for b in ("a", "b")}
    bad["a"][0][0] = float("nan")
    with pytest.raises(ValueError):
        interval(bad)
    bad["a"][0][0] = float("inf")
    with pytest.raises(ValueError):
        interval(bad)
    bad["a"][0][0] = True
    with pytest.raises(ValueError):
        interval(bad)

    # One bad block pulls lower bound below mean
    skewed = {
        "a": [[0, 0, 0], [0, 0, 0], [0, 0, 0], [0, 0, 0], [-1, -1, -1]],
        "b": [[0, 0, 0] for _ in range(5)],
    }
    mean, lower = interval(skewed)
    assert lower < mean < Decimal(0)

    # Book insertion order invariance
    assert interval(skewed) == interval({"b": skewed["b"], "a": skewed["a"]})


def _make_pair_inputs():
    specs = [
        {
            "book": "b1",
            "segment": "s1",
            "chapter_id": 1,
            "source_hash": "h1",
            "stratum": "regular",
        },
        {
            "book": "b1",
            "segment": "s1",
            "chapter_id": 2,
            "source_hash": "h2",
            "stratum": "regular",
        },
        {
            "book": "b2",
            "segment": "s2",
            "chapter_id": 10,
            "source_hash": "h10",
            "stratum": "outlier",
        },
    ]
    records = [
        {
            "freeze_digest": "f1",
            "replicate": "r1",
            "arm": "A",
            "book": "b1",
            "segment": "s1",
            "chapter_id": 1,
            "source_hash": "h1",
            "score": "8.80",
            "values": ["9.0", "8.5"],
            "route": "local",
        },
        {
            "freeze_digest": "f1",
            "replicate": "r1",
            "arm": "B",
            "book": "b1",
            "segment": "s1",
            "chapter_id": 1,
            "source_hash": "h1",
            "score": "8.85",
            "values": ["9.0", "8.7"],
            "route": "local",
            "turn_position": "t1",
        },
        {
            "freeze_digest": "f1",
            "replicate": "r1",
            "arm": "A",
            "book": "b1",
            "segment": "s1",
            "chapter_id": 2,
            "source_hash": "h2",
            "score": "8.50",
            "values": ["8.5", "8.5"],
            "route": "local",
        },
        {
            "freeze_digest": "f1",
            "replicate": "r1",
            "arm": "B",
            "book": "b1",
            "segment": "s1",
            "chapter_id": 2,
            "source_hash": "h2",
            "score": "8.60",
            "values": ["8.7", "8.5"],
            "route": "local",
            "turn_position": "t2",
        },
        {
            "freeze_digest": "f1",
            "replicate": "r1",
            "arm": "A",
            "book": "b2",
            "segment": "s2",
            "chapter_id": 10,
            "source_hash": "h10",
            "score": "9.00",
            "values": ["9.0", "9.0"],
            "route": "agy",
        },
        {
            "freeze_digest": "f1",
            "replicate": "r1",
            "arm": "B",
            "book": "b2",
            "segment": "s2",
            "chapter_id": 10,
            "source_hash": "h10",
            "score": "8.40",
            "values": ["8.0", "8.8"],
            "route": "local",
            "recovered": True,
            "turn_position": "t1",
        },
    ]
    return specs, records


def test_pair_records_rejects_mismatches_and_summarizes():
    specs, records = _make_pair_inputs()
    pairs = pair_records(specs, records, freeze_digest="f1", replicate="r1")
    assert len(pairs) == 3

    summary = summarize_paired(pairs)
    assert summary["wins"] == 1  # +0.10
    assert summary["ties"] == 1  # +0.05 exact tie band boundary
    assert summary["losses"] == 1  # -0.60
    assert summary["min_delta"] == Decimal("-0.60")
    assert summary["by_book"]["b1"] == Decimal("0.075")
    assert summary["by_route"]["agy->local"] == Decimal("-0.60")

    # Overlapping segment rejected
    with pytest.raises(ValueError, match="overlapping"):
        pair_records(
            [*specs, dict(specs[0], segment="s_dup")],
            records,
            freeze_digest="f1",
            replicate="r1",
        )

    # Duplicate record rejected
    with pytest.raises(ValueError, match="duplicate"):
        pair_records(specs, [*records, records[0]], freeze_digest="f1", replicate="r1")

    # Missing arm rejected
    with pytest.raises(ValueError, match="missing"):
        pair_records(specs, records[:-1], freeze_digest="f1", replicate="r1")

    # Mismatched source hash rejected
    bad_hash = [dict(records[0], source_hash="wrong"), *records[1:]]
    with pytest.raises(ValueError, match="source hash"):
        pair_records(specs, bad_hash, freeze_digest="f1", replicate="r1")

    # Author note excluded from prose pairing
    with pytest.raises(ValueError, match="author_note"):
        pair_records(
            [dict(specs[0], label="author_note"), *specs[1:]],
            records,
            freeze_digest="f1",
            replicate="r1",
        )


def test_build_review_queue_covers_all_triggers_and_10pct_sample():
    specs = []
    records = []
    # 12 regular chapters (triggers 10% -> ceil(12*0.1)=2 random samples)
    for cid in range(1, 13):
        specs.append(
            {
                "book": "b1",
                "segment": f"s{cid}",
                "chapter_id": cid,
                "source_hash": f"h{cid}",
                "stratum": "regular",
            }
        )
        for arm, score in (("A", "8.8"), ("B", "8.8")):
            records.append(
                {
                    "freeze_digest": "f1",
                    "replicate": "r1",
                    "arm": arm,
                    "book": "b1",
                    "segment": f"s{cid}",
                    "chapter_id": cid,
                    "source_hash": f"h{cid}",
                    "score": score if not (arm == "B" and cid == 3) else "8.2",
                    "disputed": arm == "B" and cid == 5,
                }
            )
    # 2 outlier chapters (< 5 -> both included)
    for cid in (20, 21):
        specs.append(
            {
                "book": "b2",
                "segment": f"o{cid}",
                "chapter_id": cid,
                "source_hash": f"h{cid}",
                "stratum": "outlier",
            }
        )
        for arm in ("A", "B"):
            records.append(
                {
                    "freeze_digest": "f1",
                    "replicate": "r1",
                    "arm": arm,
                    "book": "b2",
                    "segment": f"o{cid}",
                    "chapter_id": cid,
                    "source_hash": f"h{cid}",
                    "score": "8.8",
                }
            )
    pairs = pair_records(specs, records, freeze_digest="f1", replicate="r1")
    queue = build_review_queue(pairs)
    by_key = {(q["book"], q["chapter_id"]): q["reasons"] for q in queue}
    assert "drop_ge_0_50" in by_key[("b1", 3)]
    assert "disputed" in by_key[("b1", 5)]
    assert "small_stratum_lt_5" in by_key[("b2", 20)]
    assert "small_stratum_lt_5" in by_key[("b2", 21)]
    random_picked = [k for k, r in by_key.items() if "random_10pct_sample" in r]
    assert len(random_picked) == 1  # ceil(10 * 0.10) = 1
