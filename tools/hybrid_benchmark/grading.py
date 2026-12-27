"""Private blind protocol for trusted isolated native workers.

Run python -m tools.hybrid_benchmark.cli bundles --group kl_dev (or all
for the independent set after freeze). Give each grader only a single
reviews-{dev,eval}/bundles/<challenge>.json. Keep the index and prior
responses private. Register a worker's JSON via stdin with
register --group kl_dev --role first (then second, then judge if required).
Use {challenge, reviewer: canonical native worker UUID, ratings: {text-0:
{values: [meaning, fluency, voice, address, grammar], errors: integer,
findings: [distinct serious finding IDs], brackets_ok: true}, ...}}.
Values are 0..10. For author_note replace each rating by all seven
NOTE_CHECKS booleans. A judge independently rates the entire blind bundle,
but only disputed ratings count. Operators must attest independent native
worker sessions. IDs bind responses, they are not identity signatures.
"""

from collections import defaultdict
from functools import cache
from hashlib import sha256
import os
import re
import secrets
import subprocess
from uuid import UUID

from tools.hybrid_benchmark import workspace as ws, score
from tools.hybrid_benchmark.run import _digest, _load
from tools.hybrid_benchmark.evidence import _publish, _same, _revision

ROLES = ("first", "second", "judge")
MATRIX = (
    "tests/test_hybrid_benchmark_run.py",
    "tests/test_hybrid_benchmark_score.py",
    "tests/test_orchestrator_matrix_resume.py",
)


@cache
def regressions(revision):
    # Re-run the mandatory Task 17 matrix once per clean revision/process.
    args = [
        "uv",
        "run",
        "--offline",
        "--frozen",
        "python",
        "-m",
        "pytest",
        "-q",
        *MATRIX,
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    result = subprocess.run(args, cwd=ws.PROJECT_ROOT, capture_output=True, env=env)
    passed = re.search(rb"(\d+) passed in [\d.]+s", result.stdout)
    if result.returncode or not passed or not int(passed[1]) or revision != _revision():
        raise ValueError("required regression evidence missing")
    return dict(
        revision=revision,
        command=args,
        passed=int(passed[1]),
        exit_code=result.returncode,
    )


def _read(root, path, digest):
    file = ws._straight(root / path)
    if not file.is_relative_to(root):
        raise ValueError("outside private root")
    raw = file.read_bytes()
    _same(sha256(raw).hexdigest(), digest)
    return raw.decode("utf8")


def _bundles(root, rows, receipts, secret):
    grouped = defaultdict(dict)
    for row in rows:
        group = grouped[row["book_slug"], row["chapter_id"]]
        if row["branch"] in group or row["receipt"] not in receipts:
            raise ValueError("duplicate or unbound review")
        group[row["branch"]] = row
    for key, group in sorted(grouped.items()):
        _same(sorted(group), sorted(score.BRANCHES))
        trial = group["selected"]
        texts = {}
        for branch, row in group.items():
            for field in ("label", "labels_digest", "raw_hash"):
                _same(row[field], trial[field])
            for stage in row["artifacts"] if branch == "selected" else ["final"]:
                texts[branch + "/" + stage] = _read(
                    root, row["paths"][stage], row["artifacts"][stage]
                )
        seed = int(_digest([secret, key]), 16)
        opaque, mapping = score.blind(texts, seed=seed)
        challenge = _digest([seed, key, group, receipts, mapping])
        bundle = dict(
            challenge=challenge,
            label=trial["label"],
            source=_read(root, trial["raw_path"], trial["raw_hash"]),
            texts=opaque,
        )
        binding = dict(
            key=key,
            mapping=mapping,
            runs=[row["run_id"] for row in group.values()],
            digest=_digest(bundle),
        )
        yield challenge, bundle, binding


def _directory(root, scope):
    if scope not in ("dev", "eval"):
        raise ValueError("invalid scope")
    return ws._straight(root / ("reviews-" + scope))


def prepare(root, rows, receipts, scope="dev"):
    directory = _directory(root, scope)
    ws.check_target(ws.PROJECT_ROOT / "books", root, directory)
    (directory / "bundles").mkdir(parents=True)
    secret = secrets.token_hex(32)
    index = {}
    for challenge, bundle, binding in _bundles(root, rows, receipts, secret):
        _publish(directory / "bundles" / (challenge + ".json"), bundle)
        index[challenge] = binding
    _publish(directory / "index.json", dict(secret=secret, bindings=index))
    return len(index)


def _validate(response, bundle, seen):
    if response.keys() != {"reviewer", "challenge", "ratings"}:
        raise ValueError("invalid review schema")
    _same(response["challenge"], bundle["challenge"])
    uid = response["reviewer"]
    if (
        not isinstance(uid, str)
        or not UUID(uid).int
        or str(UUID(uid)) != uid
        or uid in seen
    ):
        raise ValueError("independent reviewers required")
    seen.add(uid)
    ratings = response["ratings"]
    if ratings.keys() != bundle["texts"].keys():
        raise ValueError("incomplete review")
    for rating in ratings.values():
        if bundle["label"] == "author_note":
            if rating.keys() != set(score.NOTE_CHECKS) or any(
                type(x) is not bool for x in rating.values()
            ):
                raise ValueError("invalid note checks")
        else:
            if rating.keys() != {
                "errors",
                "values",
                "findings",
                "brackets_ok",
            } or not isinstance(rating["values"], list):
                raise ValueError("invalid rating")
            score._rating(rating)
            items = rating["findings"]
            if (
                not isinstance(items, list)
                or any(not isinstance(x, str) or not x.strip() for x in items)
                or len(set(items)) != rating["errors"]
                or len(items) != rating["errors"]
            ):
                raise ValueError("invalid serious findings")
    return ratings


def _responses(directory, bundle, binding, submission=None):
    seen = set(binding["runs"])
    results = []
    seals = []
    challenge = bundle["challenge"]
    for role in ROLES:
        path = ws._straight(directory / f"{challenge}-{role}.json")
        if (
            role == "judge"
            and (submission or path.exists())
            and (
                bundle["label"] != "prose"
                or not any(
                    score.needs_adjudication(results[0][k], results[1][k])
                    for k in results[0]
                )
            )
        ):
            raise ValueError("unsolicited adjudication")
        if submission and submission[0] == role:
            response = submission[1]
            current = _validate(response, bundle, seen)
            disputed = False
            if role == "second" and bundle["label"] == "prose":
                disputed = any(
                    score.needs_adjudication(results[0][k], current[k]) for k in current
                )
            _publish(
                path,
                dict(response=response, seal=_digest([role, binding, seals, response])),
            )
            return disputed
        if not path.exists() and role == "judge" and not submission:
            break
        if not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("missing or shared response")
        record = _load(path)
        response = record["response"]
        seal = _digest([role, binding, seals, response])
        _same(record, dict(response=response, seal=seal))
        seals.append(seal)
        results.append(_validate(response, bundle, seen))
    if submission:
        raise ValueError("unknown review role")
    return results, seals


def register(root, scope, role, response):
    directory = _directory(root, scope)
    ws.check_target(ws.PROJECT_ROOT / "books", root, directory / "registration-check")
    challenge = response["challenge"]
    if not re.fullmatch("[a-f0-9]{64}", challenge):
        raise ValueError("invalid challenge")
    binding = _load(directory / "index.json")["bindings"][challenge]
    bundle = _load(directory / "bundles" / (challenge + ".json"))
    _same(_digest(bundle), binding["digest"])
    _same(bundle["challenge"], challenge)
    return _responses(directory, bundle, binding, (role, response))


def verify(root, rows, receipts, scope="dev"):
    directory = _directory(root, scope)
    if not directory.exists():
        raise ValueError("authenticated review evidence unavailable")
    index = _load(directory / "index.json")
    bindings = index["bindings"].copy()
    results = defaultdict(dict)
    evidence = []
    for challenge, bundle, binding in _bundles(root, rows, receipts, index["secret"]):
        if challenge not in bindings:
            raise ValueError("stale blind challenge")
        _same(bindings.pop(challenge), binding)
        _same(_load(directory / "bundles" / (challenge + ".json")), bundle)
        responses, seals = _responses(directory, bundle, binding)
        evidence.append(seals)
        for name, product in binding["mapping"].items():
            branch, stage = product.split("/")
            a, b, *judge = [r[name] for r in responses]
            if bundle["label"] == "author_note":
                rating = dict(
                    status="note_checked",
                    **{k: a[k] and b[k] for k in score.NOTE_CHECKS},
                )
            else:
                rating = dict(reviews=[a, b])
                if score.needs_adjudication(a, b) and judge:
                    rating["adjudication"] = judge[0]
                score.review_score(rating)
            results[(*binding["key"], branch)][stage] = rating
    if bindings:
        raise ValueError("unexpected blind challenge")
    return dict(results), _digest([index, evidence])
