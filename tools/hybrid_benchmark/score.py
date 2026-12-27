"""Independent, chapter-paired gates for native blind reviews.

Each row is one book/chapter/branch. active_seconds and agy_tokens are
additive operational contributions including retries and mining, excluding
waits and replay. input_digest covers the shared slice inputs. Ratings have
two independent reviews and an optional adjudication, or a note checklist.
"""

import math
from random import Random
import re
from statistics import fmean, pstdev

from tools.hybrid_benchmark.manifest import SliceSpec, chapter_keys, manifest_digest

NOTE_CHECKS = (
    "meaning",
    "numbers",
    "title",
    "scenes",
    "no_tail",
    "no_additions",
    "complete",
)
BRANCHES = ("L0", "selected", "A")
GROUPS = {"kl_dev": 0.8, "kl_eval": 0.8, "gz_eval": 0.9}
HISTORICAL = {1075, 1077, 1078, 1080, 1083, 1084}


def release_decision(
    groups: dict[str, bool], *, coverage: int, note_count: int, invalidated: bool
) -> bool:
    return (
        invalidated is False
        and type(coverage) is int
        and coverage == 39
        and type(note_count) is int
        and 0 <= note_count <= 2
        and isinstance(groups, dict)
        and groups.keys() == GROUPS.keys()
        and all(value is True for value in groups.values())
    )


def blind(outputs: dict, *, seed: int):
    """Call with a private per-chapter seed. Only the first mapping goes to graders."""
    names = sorted(outputs)
    Random(seed).shuffle(names)
    key = {f"text-{i}": name for i, name in enumerate(names)}
    return {k: outputs[name] for k, name in key.items()}, key


def _number(x):
    return type(x) in (int, float) and math.isfinite(x) and x >= 0


def chapter_score(values: tuple[float, float, float, float, float]) -> float:
    if len(values) != 5 or not all(_number(v) and v <= 10 for v in values):
        raise ValueError("five scores in [0,10] required")
    return (
        math.fsum(v * w for v, w in zip(values, (25, 25, 20, 15, 15), strict=True))
        / 100
    )


def _rating(r):
    if type(r["errors"]) is not int or r["errors"] < 0 or r["brackets_ok"] is not True:
        raise ValueError("invalid blind review or bracket payload")
    return chapter_score(r["values"]), r["errors"]


def needs_adjudication(first, second):
    a, x = _rating(first)
    b, y = _rating(second)
    gap = abs(a - b)
    return (
        x != y
        or gap >= 1
        or math.isclose(gap, 1, rel_tol=0, abs_tol=1e-12)
        or first.get("findings") != second.get("findings")
    )


def review_score(rating):
    first, second = rating["reviews"]
    a, x = _rating(first)
    b, _ = _rating(second)
    if needs_adjudication(first, second):
        if not rating.get("adjudication"):
            raise ValueError("adjudication required")
        return _rating(rating["adjudication"])
    return (a + b) / 2, x


def passes_group(group: str, metrics: dict) -> bool:
    m = metrics
    if group not in GROUPS or any(
        not _number(m.get(k))
        for k in ("errors", "local", "hybrid", "agy", "cost_ratio", "throughput_ratio")
    ):
        return False
    return (
        m.get("complete") is True
        and m.get("operational_ok") is True
        and m.get("failed_notes", 0) == 0
        and m["errors"] == 0
        and 7.5 <= m["local"] <= 10
        and 8 <= m["hybrid"] <= 10
        and m["agy"] <= 10
        and m["agy"] - m["hybrid"] <= 1
        and m["cost_ratio"] <= 0.15
        and m["throughput_ratio"] >= GROUPS[group]
    )


def _score_product(product, note):
    if note:
        if (
            product.get("status") != "note_checked"
            or any(product.get(k) is not None for k in ("reviews", "values", "score"))
            or not all(type(product.get(k)) is bool for k in NOTE_CHECKS)
        ):
            raise ValueError("incomplete note review")
        return None, 0
    if product.get("status") == "note_checked":
        raise ValueError("unexpected note exemption")
    return review_score(product)


def _pair(rows, spec, cid, digest):
    baseline, trial, reference = rows
    note = trial["label"] == "author_note"
    if note and not (spec.group == "gz_eval" and cid in (1515, 1519)):
        raise ValueError("unexpected note")
    for r in rows:
        if (
            r["manifest_digest"] != digest
            or not re.fullmatch("[a-f0-9]{64}", r["input_digest"])
            or r["input_digest"] != trial["input_digest"]
            or r["label"] != ("author_note" if note else "prose")
            or type(r["raw_cjk"]) is not int
            or r["raw_cjk"] <= 0
            or r["raw_cjk"] != trial["raw_cjk"]
            or type(r["agy_tokens"]) is not int
            or r["agy_tokens"] < 0
            or not _number(r["active_seconds"])
            or r["active_seconds"] <= 0
            or type(r["errors"]) is not int
            or r["errors"] < 0
        ):
            raise ValueError("unpaired or missing evidence")
    if trial["local_status"] != "complete":
        raise ValueError("missing local")
    products = {
        "local": trial["local"],
        "hybrid": trial["final"],
        "agy": reference["final"],
        "baseline": baseline["final"],
    }
    if trial.get("normalized") is not None:
        products["normalized"] = trial["normalized"]
    scores = {k: _score_product(v, note) for k, v in products.items()}
    return dict(
        note=note,
        failed_note=note
        and any(not product[k] for product in products.values() for k in NOTE_CHECKS),
        cjk=trial["raw_cjk"],
        warnings=trial.get("warnings", 0),
        cost=trial["agy_tokens"],
        reference_cost=reference["agy_tokens"],
        seconds=trial["active_seconds"],
        baseline_seconds=baseline["active_seconds"],
        errors=trial["errors"] + scores["hybrid"][1],
        operational_ok=all(
            r.get("operational_ok") is True and r.get("regressions_ok") is True
            for r in rows
        ),
        scores={k: v[0] for k, v in scores.items()},
    )


def _metrics(pairs, expected):
    prose = [p["scores"] for p in pairs if not p["note"]]

    def total(key):
        return sum(p[key] for p in pairs)

    def ratio(a, b):
        return a / b if b else None

    m = dict(
        coverage=len(pairs),
        expected=expected,
        complete=len(pairs) == expected,
        note_count=len(pairs) - len(prose),
        failed_notes=total("failed_note"),
        scored=len(prose),
        errors=total("errors"),
        qa_warnings=total("warnings"),
        warning_chapter_rate=ratio(sum(p["warnings"] > 0 for p in pairs), len(pairs)),
        agy_tokens=total("cost"),
        reference_agy_tokens=total("reference_cost"),
        active_seconds=total("seconds"),
        baseline_seconds=total("baseline_seconds"),
        raw_cjk=total("cjk"),
        errors_per_1000=ratio(1000 * total("errors"), total("cjk")),
        operational_ok=all(p["operational_ok"] for p in pairs),
        cost_ratio=ratio(total("cost"), total("reference_cost")),
        cjk_per_second=ratio(total("cjk"), total("seconds")),
        baseline_cjk_per_second=ratio(total("cjk"), total("baseline_seconds")),
        throughput_ratio=ratio(total("baseline_seconds"), total("seconds")),
    )
    # Identical CJK totals cancel in the throughput ratio.
    for name in ("local", "hybrid", "agy", "normalized", "baseline"):
        values = [p[name] for p in prose if name in p]
        m[name] = fmean(values) if values else None
        m[name + "_count"] = len(values)
    delta = [p["hybrid"] - p["agy"] for p in prose]
    m.update(
        mean_delta=fmean(delta) if delta else None,
        stddev_delta=pstdev(delta) if delta else None,
        wins=sum(x > 0 for x in delta),
        ties=delta.count(0),
        losses=sum(x < 0 for x in delta),
    )
    return m


def _diagnostics(keys, by_key):
    """Independent measurements remain visible even if another product failed."""
    result = {}
    for product, branch, stage in (
        ("hybrid", "selected", "final"),
        ("local", "selected", "local"),
        ("normalized", "selected", "normalized"),
        ("agy", "A", "final"),
        ("baseline", "L0", "final"),
    ):
        points = []
        errors = cjk = notes = 0
        for key in keys:
            row = by_key.get((*key, branch))
            if row is None or (
                stage == "local" and row.get("local_status") != "complete"
            ):
                continue
            try:
                if type(row["raw_cjk"]) is not int or row["raw_cjk"] <= 0:
                    continue
                score, count = _score_product(row[stage], row["label"] == "author_note")
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                continue
            if score is None:
                notes += 1
            else:
                points.append(score)
            errors += count
            cjk += row["raw_cjk"]
        result[product] = dict(
            mean=fmean(points) if points else None,
            count=len(points),
            notes=notes,
            errors_per_1000=1000 * errors / cjk if cjk else None,
        )
    return result


def evaluate(rows: list[dict], slices: tuple[SliceSpec, ...]) -> dict:
    digest = manifest_digest(slices)
    expected = set(chapter_keys(slices))
    by_key = {}
    for row in rows:
        key = (row["book_slug"], row["chapter_id"], row["branch"])
        if (
            key in by_key
            or key[:2] not in expected
            or key[2] not in BRANCHES
            or type(key[1]) is not int
        ):
            raise ValueError("duplicate or unexpected benchmark result")
        by_key[key] = row
    pairs = {}
    for spec in slices:
        slice_pairs = {}
        input_digests = set()
        for cid in range(spec.start, spec.end + 1):
            key = (spec.book, cid)
            try:
                batch = [by_key[(*key, branch)] for branch in BRANCHES]
                slice_pairs[key] = _pair(batch, spec, cid, digest)
                input_digests.add(batch[0]["input_digest"])
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                # Invalid or missing data never enter the mean as zeros.
                continue

        # Conflicting chapter digests make the entire slice ambiguous.
        if len(input_digests) == 1:
            pairs.update(slice_pairs)

    def report(keys):
        result = _metrics([pairs[k] for k in keys if k in pairs], len(keys))
        result["diagnostics"] = _diagnostics(keys, by_key)
        statuses = [by_key.get((*k, "selected"), {}).get("local_status") for k in keys]
        result["local_failed"] = statuses.count("local_failed")
        result["not_measured"] = statuses.count("not_measured") + statuses.count(None)
        result["local_failure_rate"] = (
            result["local_failed"] / len(keys) if keys else None
        )
        return result

    ranges = {s.key: report(chapter_keys((s,))) for s in slices}
    groups = {}
    for group in GROUPS:
        specs = tuple(s for s in slices if s.group == group)
        m = report(chapter_keys(specs))
        groups[group] = dict(m, passed=passes_group(group, m))
    history = report(
        [
            k
            for k in chapter_keys(tuple(s for s in slices if s.group == "kl_dev"))
            if k[1] in HISTORICAL
        ]
    )
    return dict(
        groups=groups,
        slices=ranges,
        historical=history,
        books={
            book: report([key for key in chapter_keys(slices) if key[0] == book])
            for book in sorted({s.book for s in slices})
        },
        coverage=len(pairs),
        passed=release_decision(
            {name: m["passed"] for name, m in groups.items()},
            coverage=len(pairs),
            note_count=sum(m["note_count"] for m in groups.values()),
            invalidated=False,
        ),
    )
