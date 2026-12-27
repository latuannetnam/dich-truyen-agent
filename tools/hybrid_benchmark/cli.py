"""Private benchmark CLI. Only verified native reviews qualify for freeze."""

import argparse
import json
from pathlib import Path
import secrets
import sys
from uuid import uuid4

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from tools.hybrid_benchmark import workspace as ws  # noqa: E402
from tools.hybrid_benchmark.prepare import prepare, read_manifest, verify_sources  # noqa: E402
from tools.hybrid_benchmark.evidence import (
    development,
    freeze_candidate,
    evaluate_all,
    prepare_reviews,
)  # noqa: E402
from tools.hybrid_benchmark.run import _load, _save, run_slice, runtime_environment  # noqa: E402
from tools.hybrid_benchmark.score import GROUPS, blind  # noqa: E402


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


def _execute(args):
    if args.action == "run" and (args.screen is not None or "B2" in args.branches):
        from tools.hybrid_benchmark.screen import execute, ScreenBlocked

        try:
            return execute(args)
        except ScreenBlocked as exc:
            print(f"blocked=1 reason={exc}", file=sys.stderr)
            return 2
    root = ws._straight(args.root)
    ws.check_target(ws.PROJECT_ROOT / "books", root, root / f"command-{uuid4().hex}")
    if args.action == "prepare":
        data = prepare(args.books, root)
        print(f"slices={len(data['slices'])} kl_dev=17 kl_eval=12 gz_eval=10")
        return 0
    if args.action == "register":
        from tools.hybrid_benchmark import grading

        disputed = grading.register(
            root,
            "dev" if args.group == "kl_dev" else "eval",
            args.role,
            json.load(sys.stdin),
        )
        print(f"registered=1 judge_required={int(disputed)}")
        return 0
    if args.action in {"freeze", "evaluate", "bundles"}:
        candidate = _load(root / "proposal.json")["candidate"]
        if args.action == "bundles":
            print(f"bundles={prepare_reviews(root, candidate, args.group)}")
        elif args.action == "freeze":
            freeze_candidate(root, candidate)
        else:
            if args.group == "all":
                result = evaluate_all(root, candidate)
                passed = result["passed"]
            else:
                result, _ = development(root, candidate)
                passed = result["groups"]["kl_dev"]["passed"]
            _save(root / f"evaluation-{uuid4().hex}.json", result)
            print(
                f"group={args.group} coverage={result['coverage']} passed={int(passed)}"
            )
            return 0 if passed else 3
        return 0
    branches = args.branches.split(",")
    if (
        (args.group != "kl_dev" and "B1" in branches)
        or args.screen is not None
        or not set(branches) <= {"L0", "A", "B1", "selected"}
        or len(set(branches)) != len(branches)
    ):
        raise ValueError("unsupported branch, screen or group")
    from tools.hybrid_benchmark.evidence import check_freeze

    frozen = check_freeze(root) if args.group != "kl_dev" else None
    slices, sources, data = read_manifest(root)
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
                frozen_digest=frozen,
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
    for action in ("prepare", "run", "freeze", "evaluate", "bundles", "register"):
        sub = actions.add_parser(action)
        sub.add_argument("--root", type=Path, default=argparse.SUPPRESS)
        if action in {"freeze", "evaluate", "bundles"}:
            sub.add_argument("--env-file", type=Path)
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
            if action == "register":
                sub.add_argument(
                    "--role", choices=["first", "second", "judge"], required=True
                )
    args = parser.parse_args(argv)
    try:
        with runtime_environment(getattr(args, "env_file", None)):
            return _execute(args)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        AttributeError,
        IndexError,
        OverflowError,
        yaml.YAMLError,
    ) as exc:
        # Avoid exposing model paths, source text or settings on the console.
        print(f"blocked=1 error={type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
