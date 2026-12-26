"""Private benchmark CLI. Native graders return reviews offline via scores.json."""

import argparse
from pathlib import Path
import secrets
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from tools.hybrid_benchmark import workspace as ws  # noqa: E402
from tools.hybrid_benchmark.prepare import prepare, read_manifest, verify_sources  # noqa: E402
from tools.hybrid_benchmark.manifest import chapter_keys  # noqa: E402
from tools.hybrid_benchmark.run import _digest, _load, _save, run_slice  # noqa: E402
from tools.hybrid_benchmark.score import GROUPS, blind, evaluate  # noqa: E402


def write_blind_bundle(root, book, chapter, outputs):
    """Isolated task supplies product text. Give graders only the bundle file."""
    ws.check_target(ws.PROJECT_ROOT / "books", root, root / "blind")
    seed = secrets.randbits(128)
    bundle, key = blind(outputs, seed=seed)
    uid = uuid4().hex
    _save(
        root / f"key-{uid}.json",
        dict(book_slug=book, chapter_id=chapter, seed=seed, key=key),
    )
    return _save(root / f"bundle-{uid}.json", bundle)


def _dev_rows(root, slices):
    rows = _load(root / "scores.json")
    keys = set(chapter_keys(tuple(s for s in slices if s.group == "kl_dev")))
    if any(
        (r["book_slug"], r["chapter_id"]) not in keys or r["label"] != "prose"
        for r in rows
    ):
        raise ValueError("unexpected development chapter")
    return rows


def _freeze(root, slices, data):
    """Freeze offline evidence. Variant execution remains separately gated."""
    proposal = _load(root / "proposal.json")
    candidate = proposal["candidate"]
    if (
        proposal["prepared_digest"] != _digest(data)
        or any(root.glob("open-*.json"))
        or not all(
            candidate[k]
            for k in ("revision", "settings", "thresholds", "prompt_digest")
        )
    ):
        raise ValueError("missing proposal evidence or prior opening")
    rows = _dev_rows(root, slices)
    if not evaluate(rows, slices)["groups"]["kl_dev"]["passed"]:
        raise ValueError("development gate failed")
    inputs = {(r["book_slug"], r["chapter_id"]): r["input_digest"] for r in rows}
    pending = {
        (s.key, b): s
        for s in slices
        if s.group == "kl_dev"
        for b in ("L0", "B1", "A", "selected")
    }
    receipts = {}
    for name in proposal["receipts"]:
        path = ws._straight(root / name)
        if not path.is_relative_to(root):
            raise ValueError("external receipt")
        summary = _load(path)
        branch = summary["branch"]
        spec = pending.pop((summary["slice_key"], branch))
        if (
            summary["manifest_digest"] != data["manifest_digest"]
            or [(r["book_slug"], r["chapter_id"], r["branch"]) for r in summary["rows"]]
            != [(*key, branch) for key in chapter_keys((spec,))]
            or any(
                inputs[key] != summary["input_digest"] for key in chapter_keys((spec,))
            )
        ):
            raise ValueError("incomplete or stale development receipt")
        receipts[name] = _digest(summary)
    if pending:
        raise ValueError("missing development branch")
    _save(root / "candidate.json", candidate)
    _save(
        root / "freeze.json",
        dict(
            config_digest=_digest(candidate),
            manifest_digest=data["manifest_digest"],
            prepared_digest=_digest(data),
            scores_digest=_digest(rows),
            receipts=receipts,
        ),
    )
    return 0


def _evaluate(root, group, slices, data):
    rows = _dev_rows(root, slices)
    if group == "all":
        freeze = _load(root / "freeze.json")
        digest = _digest(_load(root / "candidate.json"))
        if (
            freeze.get("invalidated")
            or freeze["config_digest"] != digest
            or freeze["manifest_digest"] != data["manifest_digest"]
            or freeze["prepared_digest"] != _digest(data)
            or freeze["scores_digest"] != _digest(rows)
        ):
            raise ValueError("stale freeze")
        for name, expected in freeze["receipts"].items():
            path = ws._straight(root / name)
            if not path.is_relative_to(root) or _digest(_load(path)) != expected:
                raise ValueError("changed receipt")
        independent = _load(root / "independent-scores.json")
        if any(r["config_digest"] != digest for r in independent):
            raise ValueError("wrong candidate")
        rows += independent
    labels = {(r["book_slug"], r["chapter_id"]): r["label"] for r in data["labels"]}
    for row in rows:
        key = row["book_slug"], row["chapter_id"]
        if row.get("label") != labels.get(key, "prose"):
            raise ValueError("score does not match frozen label")
    result = evaluate(rows, slices)
    _save(root / f"evaluation-{uuid4().hex}.json", result)
    if group == "all":
        ok = result["passed"]
        coverage = result["coverage"]
    else:
        ok = result["groups"][group]["passed"]
        coverage = result["groups"][group]["coverage"]
    print(f"coverage={coverage} passed={int(ok)}")
    return 0 if ok else 1


def _execute(args):
    root = ws._straight(args.root)
    ws.check_target(ws.PROJECT_ROOT / "books", root, root / f"command-{uuid4().hex}")
    if args.action == "prepare":
        data = prepare(args.books, root)
        print(f"slices={len(data['slices'])} kl_dev=17 kl_eval=12 gz_eval=10")
        return 0
    slices, sources, data = read_manifest(root)
    if args.action == "freeze":
        return _freeze(root, slices, data)
    if args.action == "evaluate":
        return _evaluate(root, args.group, slices, data)
    branches = args.branches.split(",")
    if (
        args.group != "kl_dev"
        or args.screen is not None
        or not set(branches) <= {"L0", "A", "B1"}
        or len(set(branches)) != len(branches)
    ):
        raise ValueError("unsupported branch, screen or group")
    specs = [s for s in slices if s.group == args.group]
    verify_sources(specs, sources, data)
    exit_code = 0
    for branch in branches:
        for spec in specs:
            receipt = run_slice(
                spec,
                branch,
                sources[spec.book],
                root,
                manifest=slices,
                env_file=args.env_file,
            )
            result = _load(receipt)
            count = sum(row["status"] == "completed" for row in result["rows"])
            status = result["status"]
            print(f"chapters={count} status={status}", flush=True)
            if status == "completed":
                continue
            if (
                status != "blocked"
                or not result["trace_available"]
                or result["error_code"]
                not in (None, "glossary_alias_collision", "attempts_exhausted")
            ):
                return 2
            exit_code = 3
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(".tmp-bench/v2113"))
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "run", "freeze", "evaluate"):
        sub = actions.add_parser(action)
        sub.add_argument("--root", type=Path, default=argparse.SUPPRESS)
        if action == "prepare":
            sub.add_argument("--books", type=Path, required=True)
        elif action == "run":
            sub.add_argument("--group", choices=GROUPS, required=True)
            sub.add_argument("--branches", required=True)
            sub.add_argument("--screen")
            sub.add_argument("--env-file", type=Path)
        elif action == "freeze":
            sub.add_argument("--candidate", choices=["selected"], required=True)
        else:
            sub.add_argument("--group", choices=["kl_dev", "all"], required=True)
    args = parser.parse_args(argv)
    try:
        return _execute(args)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        # Avoid exposing model paths, source text or settings on the console.
        print(f"blocked=1 error={type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
